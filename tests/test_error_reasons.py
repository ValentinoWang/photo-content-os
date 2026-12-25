"""L32 tests: unreadable errors are logged without local paths and distinguished from empty/absent."""
from __future__ import annotations

import ast
import logging
import plistlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "scripts"), str(ROOT)):
    while _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

from intake import archive_batch, inbox_desk, take_assets, work_copies
from media_ops import archive_rename, media_project_selection
from scripts.atomic_write import write_bytes_atomic, write_json_atomic
from studio.roughcut import desk_steps, refine_session
from studio.settings import archive_location_config, second_copy

SECRET_PATH = "/Users/secret-local/private-folder/data.json"


def _assert_no_path_and_has_type(caplog: pytest.LogCaptureFixture, err_type: str) -> None:
    assert err_type in caplog.text, f"expected error type {err_type} in logs: {caplog.text!r}"
    assert SECRET_PATH not in caplog.text, f"local path leaked into logs: {caplog.text!r}"
    assert "/Users/" not in caplog.text, f"local path prefix leaked into logs: {caplog.text!r}"


def test_archive_batch_backfill_locations_unreadable(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    class BadLocStore:
        def load(self):
            raise OSError(f"boom reading {SECRET_PATH}")

    app = SimpleNamespace(
        media_root=tmp_path,
        archive_roots={},
        archive_location_store=BadLocStore(),
        resolve_archive_location=lambda _lid: tmp_path,
        store=None,
    )
    with caplog.at_level(logging.WARNING):
        roots = archive_batch._backfill_candidate_roots(app, tmp_path / "index.json")
    assert tmp_path.resolve() in roots
    _assert_no_path_and_has_type(caplog, "OSError")


def test_archive_batch_backfill_workspace_unreadable(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    class BadWsStore:
        def list_projects(self):
            return [{"id": "proj_1", "local_workspace": {"connected": True}}]

        def local_workspace_path(self, _pid: str):
            raise ValueError(f"bad workspace {SECRET_PATH}")

    app = SimpleNamespace(media_root=tmp_path, archive_roots={}, store=BadWsStore())
    with caplog.at_level(logging.WARNING):
        roots = archive_batch._backfill_candidate_roots(app, tmp_path / "index.json")
    assert tmp_path.resolve() in roots
    assert "proj_1" in caplog.text
    _assert_no_path_and_has_type(caplog, "ValueError")


def test_archive_batch_backfill_project_list_unreadable(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    class BadListStore:
        def list_projects(self):
            raise OSError(f"cannot list {SECRET_PATH}")

    app = SimpleNamespace(media_root=tmp_path, archive_roots={}, store=BadListStore())
    with caplog.at_level(logging.WARNING):
        roots = archive_batch._backfill_candidate_roots(app, tmp_path / "index.json")
    assert tmp_path.resolve() in roots
    _assert_no_path_and_has_type(caplog, "OSError")


def test_inbox_desk_usage_fingerprint_unreadable(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    idx_path = tmp_path / "index.json"
    write_json_atomic(idx_path, {"assets": []})

    class BadStore:
        state_dir = tmp_path

        def list_projects(self):
            raise OSError(f"cannot read {SECRET_PATH}")

    app = SimpleNamespace(asset_index_path=idx_path, store=BadStore())
    with caplog.at_level(logging.WARNING):
        fp = inbox_desk._usage_fingerprint(app)
    assert fp is None
    _assert_no_path_and_has_type(caplog, "OSError")


def test_inbox_desk_topic_hint_unreadable_distinct_from_none(caplog: pytest.LogCaptureFixture) -> None:
    def bad_provider(_albums):
        raise RuntimeError(f"topics broken at {SECRET_PATH}")

    app_err = SimpleNamespace(topic_hint_provider=bad_provider)
    app_empty = SimpleNamespace(topic_hint_provider=lambda _albums: None)
    with caplog.at_level(logging.WARNING):
        err_hint = inbox_desk._build_topic_hint(app_err, [])
    empty_hint = inbox_desk._build_topic_hint(app_empty, [])
    assert empty_hint is None
    assert isinstance(err_hint, dict) and err_hint.get("state") == "unreadable"
    _assert_no_path_and_has_type(caplog, "RuntimeError")


def test_take_assets_raw_workspace_unreadable(caplog: pytest.LogCaptureFixture) -> None:
    class BadStore:
        def _load(self):
            raise OSError(f"store locked at {SECRET_PATH}")

        def _find(self, _data, _pid):
            return {}

    with caplog.at_level(logging.WARNING):
        raw = take_assets._raw_workspace_path(BadStore(), "proj_ws")
        err = take_assets._workspace_offline_error(BadStore(), "proj_ws")
    assert raw is None
    assert err.code == "workspace_offline"
    assert "proj_ws" in caplog.text
    _assert_no_path_and_has_type(caplog, "OSError")


def test_take_assets_cleanup_deleted_list_unreadable_keeps_marker(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    ws = tmp_path / "media" / "projects" / "proj_del"
    marker = tmp_path / "state" / "created-works" / "proj_del.json"
    write_json_atomic(
        marker,
        {
            "deleting_created_work": True,
            "workspace_path": str(ws),
            "media_root": str(tmp_path / "media"),
            "initial_files": {},
        },
    )

    class BadDeletedStore:
        state_dir = tmp_path / "state"

        def deleted_projects(self):
            raise OSError(f"deleted list corrupt at {SECRET_PATH}")

        def dismiss_deleted_project(self, *_args, **_kwargs):
            raise AssertionError("must not dismiss when list is unreadable")

    app = SimpleNamespace(store=BadDeletedStore(), media_root=tmp_path / "media")
    with mock.patch.object(take_assets, "_created_work_path", return_value=marker):
        with caplog.at_level(logging.WARNING):
            with pytest.raises(take_assets.TakeAssetsError) as exc_info:
                take_assets._finish_created_work_cleanup(app, "proj_del")
    assert exc_info.value.status == 503
    assert exc_info.value.code == "state_unavailable"
    assert marker.exists(), "marker must remain so cleanup can retry"
    assert "proj_del" in caplog.text
    _assert_no_path_and_has_type(caplog, "OSError")


def test_work_copies_check_stop_logs_without_path(caplog: pytest.LogCaptureFixture) -> None:
    def bad_stop():
        raise RuntimeError(f"stop file error {SECRET_PATH}")

    with caplog.at_level(logging.WARNING):
        stopped = work_copies._check_stop(bad_stop)
    assert stopped is False
    _assert_no_path_and_has_type(caplog, "RuntimeError")


def test_archive_rename_location_summary_unreadable_distinct_from_empty(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with mock.patch.object(
        archive_rename,
        "resolve_locations",
        side_effect=archive_rename.ArchiveLocationConfigError("storage_unavailable", SECRET_PATH),
    ):
        with caplog.at_level(logging.WARNING):
            err_res = archive_rename._location_summary(object())
    with mock.patch.object(archive_rename, "resolve_locations", return_value={"locations": []}):
        empty_res = archive_rename._location_summary(object())
    assert empty_res == {}
    assert err_res is None
    _assert_no_path_and_has_type(caplog, "ArchiveLocationConfigError")


def test_media_project_selection_version_unreadable(caplog: pytest.LogCaptureFixture) -> None:
    from importlib import metadata

    with mock.patch.object(metadata, "version", side_effect=metadata.PackageNotFoundError("mediapilot")):
        assert media_project_selection._installed_mediapilot_version() is None
    assert caplog.text == ""

    with mock.patch.object(metadata, "version", side_effect=OSError(f"bad dist at {SECRET_PATH}")):
        with caplog.at_level(logging.WARNING):
            assert media_project_selection._installed_mediapilot_version() is None
    _assert_no_path_and_has_type(caplog, "OSError")


def test_desk_steps_films_ledger_unreadable(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    app = SimpleNamespace(store=SimpleNamespace(state_dir=tmp_path))
    fake_films = {
        "versions": [{"versionId": "v1", "versionNumber": 1, "label": "第 1 版"}],
        "currentVersionId": "v1",
    }
    with (
        mock.patch.object(desk_steps.film_store, "list_films", return_value=fake_films),
        mock.patch.object(desk_steps.film_store, "_safe_project_dir", return_value=tmp_path),
        mock.patch.object(desk_steps, "read_json", side_effect=OSError(f"cannot read {SECRET_PATH}")),
    ):
        with caplog.at_level(logging.WARNING):
            _latest, _count, _label, _thumb, unreadable, final_matches = desk_steps._read_films(app, "proj_film")
    assert unreadable is True
    assert final_matches is False
    assert "proj_film" in caplog.text
    _assert_no_path_and_has_type(caplog, "OSError")


def test_refine_session_draft_job_unreadable_distinct_from_none(caplog: pytest.LogCaptureFixture) -> None:
    class BadJobStore:
        def read_job(self, _job_id: str):
            raise OSError(f"job unreadable at {SECRET_PATH}")

    service = SimpleNamespace(store=BadJobStore())
    with caplog.at_level(logging.WARNING):
        res = refine_session._is_draft_job_active(service, {"job_id": "job_123"})
    assert res is refine_session._JOB_UNREADABLE
    assert res is not None
    assert refine_session._is_draft_job_active(service, {}) is None
    _assert_no_path_and_has_type(caplog, "OSError")


def test_refine_session_watch_draft_unreadable_sets_open_error(caplog: pytest.LogCaptureFixture) -> None:
    class BadJobStore:
        def read_job(self, _job_id: str):
            raise OSError(f"job corrupt at {SECRET_PATH}")

    service = SimpleNamespace(store=BadJobStore())
    app = SimpleNamespace()
    with (
        mock.patch.object(refine_session, "for_application", return_value=service),
        mock.patch.object(refine_session, "_set_open_error") as set_err,
    ):
        with caplog.at_level(logging.WARNING):
            refine_session._watch_draft_then_open(app, "proj_watch", "job_watch")
            # Wait briefly for the short daemon thread that immediately exits after read_job raises.
            import time
            deadline = time.monotonic() + 2.0
            while not set_err.called and time.monotonic() < deadline:
                time.sleep(0.01)
    assert set_err.called
    assert set_err.call_args.args[2] == "job_unreadable"
    _assert_no_path_and_has_type(caplog, "OSError")


def test_server_close_continues_after_stop_watcher_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from studio import server as studio_server

    with (
        mock.patch("studio.speech.stop_watcher", side_effect=RuntimeError(f"watcher failed {SECRET_PATH}")),
        mock.patch.object(studio_server, "serve", wraps=studio_server.serve),
    ):
        srv = studio_server.serve(state_dir=tmp_path / "state", host="127.0.0.1", port=0)
        with caplog.at_level(logging.WARNING):
            srv.server_close()
    _assert_no_path_and_has_type(caplog, "RuntimeError")


def test_archive_location_config_darwin_plist_unreadable(caplog: pytest.LogCaptureFixture) -> None:
    bad_diskutil = subprocess.CompletedProcess(["diskutil"], 0, stdout=b"not-a-plist", stderr=b"")
    fake_mount = subprocess.CompletedProcess(["mount"], 0, stdout="", stderr="")
    with (
        mock.patch.object(archive_location_config.subprocess, "run", side_effect=[bad_diskutil, fake_mount]),
        mock.patch.object(
            archive_location_config.plistlib,
            "loads",
            side_effect=plistlib.InvalidFileException(f"bad plist {SECRET_PATH}"),
        ),
    ):
        with caplog.at_level(logging.WARNING):
            vol_id = archive_location_config._read_darwin_volume_id(Path("/Volumes/MockDisk"))
    assert vol_id is None
    _assert_no_path_and_has_type(caplog, "InvalidFileException")


def test_second_copy_auto_copy_unreadable_distinct(caplog: pytest.LogCaptureFixture) -> None:
    with mock.patch("scripts.intake.archive_replica.replica_status", side_effect=RuntimeError(f"replica failed {SECRET_PATH}")):
        with caplog.at_level(logging.WARNING):
            data, state = second_copy._load_auto_copy_state(SimpleNamespace())
    assert data is None
    assert state == "unreadable"
    _assert_no_path_and_has_type(caplog, "RuntimeError")


def test_script_sheet_no_circular_import_and_hook_registered() -> None:
    desk_sheet_path = ROOT / "studio" / "script_sheet" / "desk_sheet.py"
    tree = ast.parse(desk_sheet_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "script_sheet" in node.module:
            names = [alias.name for alias in node.names]
            assert "ai" not in names and not node.module.endswith(".ai"), (
                f"desk_sheet.py must not import ai: {node.module} {names}"
            )
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.endswith("script_sheet.ai"), f"desk_sheet.py must not import {alias.name}"

    from studio.script_sheet import ai, desk_sheet

    assert ai.resume_pending in desk_sheet._AFTER_RESUME_HOOKS


_ALLOWED_BROWSER_DENIED = {
    "studio/desk/policy.py",
    "studio/routes/shell.py",
    "studio/settings/works.py",
}

# Legacy 403 "denied" sites have all migrated to "folder_denied";
# exact counts stay pinned at empty so any new regression fails.
_LEGACY_DENIED_COUNTS: dict[str, int] = {}


def _scan_403_denied_sites(root: Path) -> list[tuple[str, int]]:
    def _is_403(node: ast.AST) -> bool:
        return isinstance(node, ast.Constant) and node.value == 403

    def _is_denied(node: ast.AST) -> bool:
        return isinstance(node, ast.Constant) and node.value == "denied"

    def _has_code_denied(node: ast.AST) -> bool:
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "code" and _is_denied(v):
                    return True
                if _has_code_denied(v):
                    return True
        elif isinstance(node, ast.Call):
            return any(_has_code_denied(a) for a in node.args) or any(
                _has_code_denied(kw.value) for kw in node.keywords
            )
        return False

    found: list[tuple[str, int]] = []
    for sub in ("studio", "scripts"):
        base = root / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    args = list(node.args) + [kw.value for kw in node.keywords]
                    if any(_is_403(a) for a in args) and any(_is_denied(a) for a in args):
                        found.append((rel, node.lineno))
                elif isinstance(node, ast.Tuple) and len(node.elts) >= 2:
                    if _is_403(node.elts[0]) and _has_code_denied(node.elts[1]):
                        found.append((rel, node.lineno))
    return sorted(found)


def _check_403_denied_counts(
    sites: list[tuple[str, int]],
    allowed: set[str],
    legacy: dict[str, int],
) -> tuple[list[str], list[str]]:
    by_file: dict[str, list[int]] = {}
    for rel, lineno in sites:
        by_file.setdefault(rel, []).append(lineno)

    unexpected: list[str] = []
    stale: list[str] = []
    for rel, lines in sorted(by_file.items()):
        if rel in allowed:
            continue
        limit = legacy.get(rel, 0)
        if len(lines) > limit:
            for ln in lines:
                unexpected.append(f"{rel}:{ln}")
    for rel, expected in sorted(legacy.items()):
        if rel in allowed:
            stale.append(f"{rel} (已在永久放行名单)")
            continue
        actual = len(by_file.get(rel, []))
        if actual < expected:
            stale.append(f"{rel} (名单写 {expected}，实际 {actual})")
    return unexpected, stale


def test_only_allowed_files_raise_403_denied() -> None:
    sites = _scan_403_denied_sites(ROOT)
    unexpected, stale = _check_403_denied_counts(sites, _ALLOWED_BROWSER_DENIED, _LEGACY_DENIED_COUNTS)
    assert not unexpected, (
        "403 错误码 'denied' 只允许用于本机网页确认；文件夹不让读请改用 'folder_denied'。多出的位置："
        + ", ".join(unexpected)
    )
    assert not stale, "已经换掉了，把名单里这一行删掉：" + ", ".join(stale)


def test_403_denied_guard_rejects_extra_and_stale_entries() -> None:
    allowed = {"studio/desk/policy.py"}
    legacy = {"scripts/media_ops/local_mend.py": 1}

    unexpected, stale = _check_403_denied_counts(
        [("scripts/media_ops/local_mend.py", 10), ("studio/routes/edit.py", 94)],
        allowed,
        legacy,
    )
    assert unexpected == ["studio/routes/edit.py:94"]
    assert stale == []

    unexpected2, stale2 = _check_403_denied_counts([], allowed, legacy)
    assert unexpected2 == []
    assert stale2 and "scripts/media_ops/local_mend.py" in stale2[0]


def test_l34b_edit_resolve_local_ref_permission_error_returns_folder_denied(tmp_path: Path, monkeypatch) -> None:
    from studio.desk.registry import Registry
    from studio.project_store import ProjectStore
    from studio.routes import edit as edit_routes
    from studio.server import StudioApplication

    state_dir = tmp_path / "state"
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_dir))
    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="权限测试", local_workspace=str(media_dir))
    target = media_dir / "cut.mp4"
    write_bytes_atomic(target, b"mp4")

    reg = Registry()
    edit_routes.register(reg)
    ctx = SimpleNamespace(app=app, headers={}, method="POST", path="/api/desk/run/film.add")

    real_resolve = Path.resolve

    def _deny_target(self: Path, strict: bool = False) -> Path:
        if strict and self.name == "cut.mp4":
            raise PermissionError("blocked")
        return real_resolve(self, strict=strict)

    with mock.patch.object(Path, "resolve", _deny_target):
        status, body = reg.dispatch(ctx, "film.add", {
            "projectId": project["id"],
            "revision": 1,
            "sourceKind": "manual",
            "exportId": "exp_perm",
            "localRef": str(target),
            "sha256": "0" * 64,
        })
    assert status == 403
    assert body["error"]["code"] == "folder_denied"
    assert "所在的文件夹不让读" in body["error"]["message"]


def test_l34b_edit_resolve_local_ref_outside_allowed(tmp_path: Path, monkeypatch) -> None:
    from studio.desk.registry import Registry
    from studio.project_store import ProjectStore
    from studio.routes import edit as edit_routes
    from studio.server import StudioApplication

    state_dir = tmp_path / "state"
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)
    outside = tmp_path / "outside.mp4"
    write_bytes_atomic(outside, b"outside")
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_dir))
    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="越界测试", local_workspace=str(media_dir))

    reg = Registry()
    edit_routes.register(reg)
    ctx = SimpleNamespace(app=app, headers={}, method="POST", path="/api/desk/run/film.add")

    status, body = reg.dispatch(ctx, "film.add", {
        "projectId": project["id"],
        "revision": 1,
        "sourceKind": "manual",
        "exportId": "exp_outside",
        "localRef": str(outside),
        "sha256": "0" * 64,
    })
    assert status == 403
    assert body["error"]["code"] == "outside_allowed"
    assert "不在允许读取的目录里" in body["error"]["message"]


def test_l34b_edit_handle_permission_error_returns_folder_denied(tmp_path: Path, monkeypatch) -> None:
    from studio.desk.registry import Registry
    from studio.project_store import ProjectStore
    from studio.routes import edit as edit_routes
    from studio.server import StudioApplication

    state_dir = tmp_path / "state"
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(media_dir))
    app = StudioApplication(ProjectStore(state_dir))
    project = app.store.create_project(title="成片目录权限", local_workspace=str(media_dir))

    reg = Registry()
    edit_routes.register(reg)
    ctx = SimpleNamespace(app=app, headers={}, method="POST", path="/api/desk/run/film.list")

    with mock.patch.object(edit_routes, "list_films", side_effect=PermissionError("no access")):
        status, body = reg.dispatch(ctx, "film.list", {"projectId": project["id"]})
    assert status == 403
    assert body["error"]["code"] == "folder_denied"
    assert body["error"]["message"] == "成片目录不让读，请检查文件夹权限"


def test_l34b_footage_read_permission_error_direct_and_chained_returns_folder_denied(tmp_path: Path) -> None:
    from intake import asset_library_index
    from studio.routes import footage as footage_routes

    ctx = SimpleNamespace(app=SimpleNamespace(asset_index_path=tmp_path / "asset-library-index.json"))

    with mock.patch.object(asset_library_index, "load_index", side_effect=PermissionError("direct")):
        status, body = footage_routes._read(ctx, "assets.list", {})
    assert status == 403
    assert body["error"]["code"] == "folder_denied"
    assert body["error"]["message"] == "素材库所在的文件夹不让读"

    def _raise_chained(_path: Path):
        try:
            raise PermissionError("chained")
        except PermissionError as exc:
            raise asset_library_index.AssetIndexError("unreadable index") from exc

    with mock.patch.object(asset_library_index, "load_index", side_effect=_raise_chained):
        status2, body2 = footage_routes._read(ctx, "assets.list", {})
    assert status2 == 403
    assert body2["error"]["code"] == "folder_denied"
    assert body2["error"]["message"] == "素材库所在的文件夹不让读"
