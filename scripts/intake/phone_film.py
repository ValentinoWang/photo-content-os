#!/usr/bin/env python3
"""Safe Mac-side explicit import of a finalized film into the local Photos library (P04)."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord


_REPO_ROOT = _Path(__file__).resolve().parents[2]
_SCRIPTS_ROOT = _Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_REPO_ROOT))
if str(_SCRIPTS_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_SCRIPTS_ROOT))

import argparse
import json
import logging
import os
import re
import secrets
import shutil
import stat
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from scripts.atomic_write import write_json_atomic
from scripts.intake import photos_album_pull
from scripts.media import file_sha256, path_inside
from scripts.runtime_paths import local_media_root
from studio.roughcut import film_store
from studio.roughcut.constants import (
    FILM_FILENAME,
    FILM_LEDGER_FILENAME,
    FILM_MAX_BYTES,
    FILM_SHA256_LEN,
    FILM_STATE_READY,
    FILM_VERSIONS_DIRNAME,
)


logger = logging.getLogger(__name__)

LEDGER_SCHEMA_VERSION = 1
STATE_SUBDIR = "phone-film"
LEDGER_FILENAME = "film-import-ledger.json"
LOCK_FILENAME = ".phone-film.lock"
APP_LOCK_FILENAME = ".film-import.app.lock"
INTENTS_DIRNAME = "intents"
STUDIO_STATE_DIR_ENV = "STUDIO_STATE_DIR"
FILM_IMPORT_TIMEOUT_SECONDS = 300
FILM_CHECK_TIMEOUT_SECONDS = 120

_SHA256_RE = re.compile(rf"^[0-9a-f]{{{FILM_SHA256_LEN}}}$")
_SAFE_CODE_MESSAGES: dict[str, str] = {
    "imported": "已将当前定版成片安全导入照片库。",
    "already_imported": "当前定版成片已导入照片库，无需重复导入。",
    "reconciled": "已核对照片库，上次导入的当前定版成片已存在，已补记回执且未重复导入。",
    "confirm_required": "导入照片库前必须显式确认（--confirm）。",
    "film_invalid": "作品编号或成片记录格式无效。",
    "project_not_found": "找不到对应的作品项目。",
    "project_store_unreadable": "作品列表文件损坏或不可读，已停止导入。",
    "films_unreadable": "成片台账损坏或不可读，已停止导入。",
    "folder_denied": "成片目录不可读，请检查文件夹权限。",
    "not_final": "当前作品尚未定版，只有定版成片才能导入照片库。",
    "version_mismatch": "只能导入当前定版成片，不能导入草稿或已替换的旧版。",
    "version_ownership_mismatch": "成片版本归属与当前项目不一致，已拒绝导入。",
    "version_failed": "当前定版成片未通过检查或仍在检查中，不能导入照片库。",
    "film_not_found": "找不到这一版成片记录。",
    "path_out_of_bounds": "成片文件路径越界或为符号链接，已拒绝导入。",
    "film_missing": "成片视频文件缺失，已停止导入。",
    "film_unreadable": "成片视频文件不可读，请检查权限后重试。",
    "film_content_mismatch": "成片文件内容或大小与定版记录不一致，已拒绝导入。",
    "busy": "已有另一个成片导入任务正在运行，请稍后再试。",
    "previous_write_running": "上一次成片导入进程仍在运行，请等待其结束后再重试。",
    "ledger_unreadable": "本机导入回执账本损坏或不可读，已停止以免重复导入。",
    "import_outcome_unknown": "上次导入结果未明或核对无法确定，已停止且未盲目重导。",
    "unsupported_platform": "仅支持在 macOS 上导入照片库，非 macOS 环境不能代替真机导入。",
    "no_sign_identity": "未找到可用的代码签名身份，已拒绝临时签名。",
    "sign_identity_missing": "之前记录的签名证书已失效，请检查证书后重试。",
    "sign_identity_unreadable": "签名指纹记录损坏或不可读，请修复后重试。",
    "sign_identity_query_failed": "无法读取本机代码签名身份列表。",
    "build_failed": "编译照片导出小程序失败。",
    "codesign_failed": "照片导出小程序代码签名失败。",
    "codesign_verify_failed": "照片导出小程序签名校验未通过。",
    "swiftc_missing": "本机未找到编译工具，无法编译照片导出小程序。",
    "source_missing": "缺少照片导出小程序源码或配置。",
    "helper_launch_failed": "无法启动照片导出小程序。",
    "auth_not_determined": "尚未授予照片访问权限，请先完成授权后再导入。",
    "auth_denied": "照片访问权限已被拒绝，请在系统设置开启完全访问后重试。",
    "auth_restricted": "照片访问受系统策略限制，无法导入成片。",
    "auth_limited": "当前仅为部分照片权限，拒绝导入成片，请改为完全访问。",
    "auth_timeout": "等待照片授权超时。",
    "auth_unknown": "无法确认照片访问权限。",
    "invalid_argument": "参数无效。",
    "state_unwritable": "本机导入状态目录不可写，已停止导入。",
}

# Codes that prove the Swift helper never reached PHPhotoLibrary.performChangesAndWait.
_PRE_WRITE_DEFINITE_FAILURES = frozenset(
    {
        "unsupported_platform",
        "no_sign_identity",
        "sign_identity_missing",
        "sign_identity_unreadable",
        "sign_identity_query_failed",
        "build_failed",
        "codesign_failed",
        "codesign_verify_failed",
        "swiftc_missing",
        "source_missing",
        "previous_write_running",
        "auth_not_determined",
        "auth_denied",
        "auth_restricted",
        "auth_limited",
        "auth_timeout",
        "auth_unknown",
        "invalid_argument",
        "path_out_of_bounds",
        "film_missing",
        "film_unreadable",
        "film_content_mismatch",
    }
)


def _now_local() -> datetime:
    return datetime.now().astimezone()


def _default_state_dir() -> Path:
    configured = os.environ.get(STUDIO_STATE_DIR_ENV, "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return (Path.home() / ".photo-content-os" / "studio").resolve()


def _resolve_state_dir(state_dir: str | Path | None) -> Path:
    if state_dir is not None:
        return Path(state_dir).expanduser().resolve()
    return _default_state_dir()


def _film_state_root(media_root: str | Path | None = None) -> Path:
    return local_media_root(media_root) / ".desk-state" / STATE_SUBDIR


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _write_private_json(path: Path, payload: JsonRecord) -> None:
    _ensure_private_dir(path.parent)
    write_json_atomic(path, payload, sort_keys=True, fsync=True, cleanup="error")
    os.chmod(path, 0o600)


def _safe_message(code: str) -> str:
    return _SAFE_CODE_MESSAGES.get(code, "成片导入未完成，请检查后重试。")


def _result_payload(
    *,
    ok: bool,
    code: str,
    project_id: str | None = None,
    version_id: str | None = None,
    final_version_id: str | None = None,
    sha256: str | None = None,
    byte_size: int | None = None,
    imported: bool = False,
    deduped: bool = False,
    receipt_id: str | None = None,
    imported_at: str | None = None,
    authorization: str | None = None,
    limited: bool = False,
) -> JsonRecord:
    """Build a privacy-clean public response (never includes paths, album names, or Photos IDs)."""
    return {
        "ok": ok,
        "code": code,
        "projectId": project_id,
        "versionId": version_id,
        "finalVersionId": final_version_id,
        "sha256": sha256,
        "byteSize": byte_size,
        "imported": imported,
        "deduped": deduped,
        "receiptId": receipt_id,
        "importedAt": imported_at,
        "authorization": authorization,
        "limited": limited,
        "uploaded": False,
        "albumCreated": False,
        "message": _safe_message(code),
    }


def _check_project_store(state_dir: Path, project_id: str) -> str | None:
    """Validate project existence in creative-projects.json when present (BE-11 compliant)."""
    store_path = state_dir / "creative-projects.json"
    try:
        raw = store_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return "project_store_unreadable"
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return "project_store_unreadable"
    if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
        return "project_store_unreadable"
    for row in data["projects"]:
        if isinstance(row, dict) and row.get("id") == project_id:
            return None
    return "project_not_found"


def _check_ledger_project_ownership(state_dir: Path, project_id: str) -> str | None:
    """Verify the film ledger itself declares the same projectId."""
    project_dir = film_store._safe_project_dir(state_dir, project_id)
    ledger_path = project_dir / FILM_LEDGER_FILENAME
    try:
        raw = ledger_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except PermissionError:
        return "folder_denied"
    except OSError:
        return "films_unreadable"
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return "films_unreadable"
    if not isinstance(data, dict):
        return "films_unreadable"
    if data.get("projectId") != project_id:
        return "version_ownership_mismatch"
    return None


def _validate_managed_film_file(
    state_dir: Path,
    project_id: str,
    version_id: str,
    record: JsonRecord,
) -> tuple[Path | None, str | None, int | None, str | None]:
    """Validate managed path (no traversal/symlinks) and video content (size + sha256)."""
    stored_raw = record.get("storedPath")
    if not isinstance(stored_raw, str) or not stored_raw.strip():
        return None, None, None, "film_missing"

    expected_sha = str(record.get("sha256") or "").lower()
    if not _SHA256_RE.match(expected_sha):
        return None, None, None, "film_content_mismatch"

    expected_size = record.get("byteSize")
    if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size <= 0 or expected_size > FILM_MAX_BYTES:
        return None, None, None, "film_content_mismatch"

    project_dir = film_store._safe_project_dir(state_dir, project_id)
    versions_dir = project_dir / FILM_VERSIONS_DIRNAME
    expected_version_dir = versions_dir / version_id
    expected_film_path = expected_version_dir / FILM_FILENAME

    # Reject symlinks along the managed directory chain or on the target itself.
    for candidate in (project_dir, versions_dir, expected_version_dir):
        try:
            if candidate.is_symlink():
                return None, None, None, "path_out_of_bounds"
        except OSError:
            return None, None, None, "film_unreadable"

    raw_path = Path(stored_raw)
    # Check lexical path first so a missing outside path reports path_out_of_bounds, not film_missing.
    norm_raw = Path(os.path.normpath(str(raw_path)))
    norm_expected = Path(os.path.normpath(str(expected_film_path)))
    if norm_raw != norm_expected:
        # Also test resolved containment in case state_dir itself is behind a macOS /var -> /private/var alias.
        try:
            resolved_expected_dir = expected_version_dir.resolve()
            resolved_expected_film = resolved_expected_dir / FILM_FILENAME
            if Path(os.path.normpath(str(raw_path.parent.resolve() / raw_path.name))) != resolved_expected_film:
                return None, None, None, "path_out_of_bounds"
        except OSError:
            return None, None, None, "path_out_of_bounds"

    try:
        lst = os.lstat(raw_path)
    except FileNotFoundError:
        return None, None, None, "film_missing"
    except PermissionError:
        return None, None, None, "film_unreadable"
    except OSError:
        return None, None, None, "film_unreadable"

    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
        return None, None, None, "path_out_of_bounds"

    try:
        resolved_version_dir = expected_version_dir.resolve(strict=True)
        resolved_film = raw_path.resolve(strict=True)
    except FileNotFoundError:
        return None, None, None, "film_missing"
    except OSError:
        return None, None, None, "film_unreadable"

    if not path_inside(resolved_film, resolved_version_dir) or resolved_film != (resolved_version_dir / FILM_FILENAME):
        return None, None, None, "path_out_of_bounds"

    actual_size = int(lst.st_size)
    if actual_size <= 0 or actual_size > FILM_MAX_BYTES or actual_size != expected_size:
        return None, None, None, "film_content_mismatch"

    try:
        actual_sha = file_sha256(resolved_film)
    except OSError:
        return None, None, None, "film_unreadable"

    if actual_sha != expected_sha:
        return None, None, None, "film_content_mismatch"

    return resolved_film, actual_sha, actual_size, None


def _validate_final_film(
    state_dir: Path,
    project_id: str,
    requested_version_id: str | None,
) -> tuple[JsonRecord | None, JsonRecord | None]:
    """Validate project, finalVersionId, version ownership, readiness, path, and content."""
    if not isinstance(project_id, str) or not film_store._SAFE_ID_RE.match(project_id):
        return None, _result_payload(ok=False, code="film_invalid")

    proj_err = _check_project_store(state_dir, project_id)
    if proj_err is not None:
        return None, _result_payload(ok=False, code=proj_err, project_id=project_id)

    own_err = _check_ledger_project_ownership(state_dir, project_id)
    if own_err is not None:
        return None, _result_payload(ok=False, code=own_err, project_id=project_id)

    try:
        films = film_store.list_films(state_dir, project_id=project_id)
    except film_store.FilmStoreError as exc:
        code = exc.code if exc.code in _SAFE_CODE_MESSAGES else "films_unreadable"
        return None, _result_payload(ok=False, code=code, project_id=project_id)

    final_version_id = films.get("finalVersionId")
    if not isinstance(final_version_id, str) or not final_version_id.strip():
        return None, _result_payload(
            ok=False,
            code="not_final",
            project_id=project_id,
            version_id=requested_version_id,
        )

    if requested_version_id is not None and requested_version_id != final_version_id:
        return None, _result_payload(
            ok=False,
            code="version_mismatch",
            project_id=project_id,
            version_id=requested_version_id,
            final_version_id=final_version_id,
        )

    try:
        record = film_store.show_film(
            state_dir,
            project_id=project_id,
            version_id=final_version_id,
            include_stored_path=True,
        )
    except film_store.FilmStoreError as exc:
        code = exc.code if exc.code in _SAFE_CODE_MESSAGES else "film_not_found"
        return None, _result_payload(
            ok=False,
            code=code,
            project_id=project_id,
            version_id=final_version_id,
            final_version_id=final_version_id,
        )

    if record.get("projectId") != project_id or record.get("versionId") != final_version_id:
        return None, _result_payload(
            ok=False,
            code="version_ownership_mismatch",
            project_id=project_id,
            version_id=final_version_id,
            final_version_id=final_version_id,
        )

    if record.get("checkOpen") is True or record.get("state") != FILM_STATE_READY:
        return None, _result_payload(
            ok=False,
            code="version_failed",
            project_id=project_id,
            version_id=final_version_id,
            final_version_id=final_version_id,
        )
    try:
        film_store.check_version_finalizable(record)
    except film_store.FilmStoreError:
        return None, _result_payload(
            ok=False,
            code="version_failed",
            project_id=project_id,
            version_id=final_version_id,
            final_version_id=final_version_id,
        )

    film_path, actual_sha, actual_size, file_err = _validate_managed_film_file(
        state_dir, project_id, final_version_id, record
    )
    if file_err is not None or film_path is None or actual_sha is None or actual_size is None:
        return None, _result_payload(
            ok=False,
            code=file_err or "film_content_mismatch",
            project_id=project_id,
            version_id=final_version_id,
            final_version_id=final_version_id,
        )

    return (
        {
            "projectId": project_id,
            "versionId": final_version_id,
            "finalVersionId": final_version_id,
            "filmPath": film_path,
            "expectedFilename": film_path.name,
            "sha256": actual_sha,
            "byteSize": actual_size,
        },
        None,
    )


def _load_import_ledger(ledger_path: Path) -> tuple[JsonRecord | None, str | None]:
    """Load local private receipt/intent ledger. Missing != unreadable (BE-11)."""
    try:
        raw = ledger_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema_version": LEDGER_SCHEMA_VERSION, "imports": {}, "intents": {}}, None
    except OSError:
        return None, "ledger_unreadable"

    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None, "ledger_unreadable"

    if (
        not isinstance(data, dict)
        or data.get("schema_version") != LEDGER_SCHEMA_VERSION
        or not isinstance(data.get("imports"), dict)
        or not isinstance(data.get("intents"), dict)
    ):
        return None, "ledger_unreadable"
    return data, None


def _probe_app_lock(app_lock_path: Path) -> str | None:
    """Return error code if the previous helper process still holds .film-import.app.lock."""
    try:
        with photos_album_pull.acquire_file_lock(app_lock_path) as available:
            if available:
                return None
    except OSError:
        return "state_unwritable"
    return "previous_write_running"


def _read_intent_result_asset_id(intent_dir: Path) -> str | None:
    """Recover asset localIdentifier if Swift atomically wrote result.json before caller crashed."""
    res_path = intent_dir / "result.json"
    try:
        raw = res_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError, TypeError):
        return None
    if isinstance(data, dict) and data.get("ok") is True:
        lid = data.get("localIdentifier")
        if isinstance(lid, str) and lid.strip():
            return lid.strip()
    return None


def _reconcile_pending_intent(
    intent: JsonRecord,
    *,
    state_root: Path,
    build_root: Path | None,
    launcher: photos_album_pull.HelperLauncher | None,
    prompt: bool,
) -> tuple[str, str | None, str | None]:
    """Reconcile an unknown/pending import against Photos via read-only film-check.

    Returns (outcome, local_identifier, error_code):
    - outcome == "present": confirmed in Photos library, local_identifier non-empty.
    - outcome == "absent": confirmed absent in Photos library, safe to proceed.
    - outcome == "auth_error": authorization blocked check; error_code is auth_*.
    - outcome == "unknown": cannot confirm; MUST NOT blindly re-import.
    """
    intent_id = str(intent.get("intentId") or "")
    intent_dir = state_root / INTENTS_DIRNAME / intent_id if intent_id else None
    known_asset_id = intent.get("candidateAssetId")
    if not isinstance(known_asset_id, str) or not known_asset_id.strip():
        known_asset_id = _read_intent_result_asset_id(intent_dir) if intent_dir else None

    check_dir = state_root / INTENTS_DIRNAME / f"check-{secrets.token_hex(8)}"
    _ensure_private_dir(check_dir)
    check_result_path = check_dir / "check.json"
    try:
        args = ["--mode", "film-check", "--result", str(check_result_path)]
        if known_asset_id:
            args.extend(["--asset-id", known_asset_id])
        else:
            args.extend(
                [
                    "--expected-filename",
                    str(intent.get("expectedFilename") or FILM_FILENAME),
                    "--expected-size",
                    str(int(intent.get("byteSize") or 0)),
                ]
            )
        if prompt:
            args.append("--prompt")
        raw = photos_album_pull.invoke_helper(
            args,
            result_path=check_result_path,
            build_root=build_root,
            launcher=launcher,
            timeout=FILM_CHECK_TIMEOUT_SECONDS,
        )
    finally:
        shutil.rmtree(check_dir, ignore_errors=True)

    auth = raw.get("authorization")
    code = str(raw.get("code") or "")
    if code.startswith("auth_") or (isinstance(auth, str) and auth != "authorized" and not raw.get("ok")):
        auth_code = code if code.startswith("auth_") else f"auth_{auth}"
        if auth_code not in _SAFE_CODE_MESSAGES:
            auth_code = "auth_unknown"
        return "auth_error", None, auth_code

    if not raw.get("ok") or auth != "authorized":
        return "unknown", None, "import_outcome_unknown"

    state = raw.get("state")
    if state == "present":
        lid = raw.get("localIdentifier")
        if isinstance(lid, str) and lid.strip():
            return "present", lid.strip(), None
        return "unknown", None, "import_outcome_unknown"
    if state == "absent":
        return "absent", None, None
    return "unknown", None, "import_outcome_unknown"


def _cleanup_intent_dir(state_root: Path, intent: JsonRecord | None) -> None:
    if not isinstance(intent, dict):
        return
    intent_id = intent.get("intentId")
    if isinstance(intent_id, str) and re.fullmatch(r"[0-9a-f]{16,64}", intent_id):
        shutil.rmtree(state_root / INTENTS_DIRNAME / intent_id, ignore_errors=True)


def import_final(
    project_id: str,
    *,
    version_id: str | None = None,
    confirm: bool = False,
    state_dir: str | Path | None = None,
    media_root: str | Path | None = None,
    build_root: Path | None = None,
    launcher: photos_album_pull.HelperLauncher | None = None,
    prompt: bool = False,
    now_fn: Callable[[], datetime] = _now_local,
) -> JsonRecord:
    """Explicitly import the current finalized film of a project into Mac Photos library.

    Validates project, finalVersionId, version ownership, readiness, managed path, and sha256.
    Persists an intent before invoking the signed PhotoKit helper, reconciles unknown outcomes
    read-only before any retry, and stores Photos asset IDs only in the 0600 local ledger.
    Never creates a third album, never uploads video, and never mutates the original file.
    """
    if not isinstance(project_id, str) or not film_store._SAFE_ID_RE.match(project_id):
        return _result_payload(ok=False, code="film_invalid")

    if not confirm:
        return _result_payload(
            ok=False,
            code="confirm_required",
            project_id=project_id,
            version_id=version_id,
        )

    resolved_state_dir = _resolve_state_dir(state_dir)
    validated, err_payload = _validate_final_film(resolved_state_dir, project_id, version_id)
    if err_payload is not None or validated is None:
        return err_payload or _result_payload(ok=False, code="film_invalid", project_id=project_id)

    final_vid = validated["finalVersionId"]
    actual_sha = validated["sha256"]
    actual_size = validated["byteSize"]
    film_path: Path = validated["filmPath"]
    expected_filename: str = validated["expectedFilename"]
    import_key = f"{project_id}:{final_vid}"

    state_root = _film_state_root(media_root)
    try:
        _ensure_private_dir(state_root)
    except OSError:
        return _result_payload(
            ok=False,
            code="state_unwritable",
            project_id=project_id,
            version_id=final_vid,
            final_version_id=final_vid,
            sha256=actual_sha,
            byte_size=actual_size,
        )

    lock_path = state_root / LOCK_FILENAME
    app_lock_path = state_root / APP_LOCK_FILENAME
    ledger_path = state_root / LEDGER_FILENAME

    try:
        lock_ctx = photos_album_pull.acquire_file_lock(lock_path)
    except OSError:
        return _result_payload(
            ok=False,
            code="state_unwritable",
            project_id=project_id,
            version_id=final_vid,
            final_version_id=final_vid,
        )

    with lock_ctx as acquired:
        if not acquired:
            return _result_payload(
                ok=False,
                code="busy",
                project_id=project_id,
                version_id=final_vid,
                final_version_id=final_vid,
                sha256=actual_sha,
                byte_size=actual_size,
            )

        # Re-verify finalVersionId under lock to prevent mid-flight version swap.
        try:
            current_films = film_store.list_films(resolved_state_dir, project_id=project_id)
        except film_store.FilmStoreError as exc:
            code = exc.code if exc.code in _SAFE_CODE_MESSAGES else "films_unreadable"
            return _result_payload(ok=False, code=code, project_id=project_id)
        if current_films.get("finalVersionId") != final_vid:
            return _result_payload(
                ok=False,
                code="version_mismatch",
                project_id=project_id,
                version_id=final_vid,
                final_version_id=current_films.get("finalVersionId"),
            )

        ledger, ledger_err = _load_import_ledger(ledger_path)
        if ledger_err is not None or ledger is None:
            return _result_payload(
                ok=False,
                code=ledger_err or "ledger_unreadable",
                project_id=project_id,
                version_id=final_vid,
                final_version_id=final_vid,
                sha256=actual_sha,
                byte_size=actual_size,
            )

        existing_receipt = ledger["imports"].get(import_key)
        if isinstance(existing_receipt, dict) and existing_receipt.get("sha256") == actual_sha:
            logger.info("phone_film.already_imported project=%s version=%s", project_id, final_vid)
            return _result_payload(
                ok=True,
                code="already_imported",
                project_id=project_id,
                version_id=final_vid,
                final_version_id=final_vid,
                sha256=actual_sha,
                byte_size=actual_size,
                imported=False,
                deduped=True,
                receipt_id=str(existing_receipt.get("receiptId") or ""),
                imported_at=existing_receipt.get("importedAt"),
                authorization="authorized",
            )

        app_lock_err = _probe_app_lock(app_lock_path)
        if app_lock_err is not None:
            return _result_payload(
                ok=False,
                code=app_lock_err,
                project_id=project_id,
                version_id=final_vid,
                final_version_id=final_vid,
                sha256=actual_sha,
                byte_size=actual_size,
            )

        # Unknown/pending intent from a previous interrupted run: reconcile read-only FIRST.
        pending_intent = ledger["intents"].get(import_key)
        if isinstance(pending_intent, dict) and pending_intent.get("sha256") == actual_sha:
            outcome, found_lid, check_err = _reconcile_pending_intent(
                pending_intent,
                state_root=state_root,
                build_root=build_root,
                launcher=launcher,
                prompt=prompt,
            )
            if outcome == "present" and found_lid:
                now_iso = now_fn().isoformat()
                receipt_id = secrets.token_hex(16)
                ledger["imports"][import_key] = {
                    "receiptId": receipt_id,
                    "projectId": project_id,
                    "versionId": final_vid,
                    "sha256": actual_sha,
                    "byteSize": actual_size,
                    "importedAt": now_iso,
                    "reconciled": True,
                    "assetLocalIdentifier": found_lid,
                }
                ledger["intents"].pop(import_key, None)
                _write_private_json(ledger_path, ledger)
                _cleanup_intent_dir(state_root, pending_intent)
                logger.info("phone_film.reconciled project=%s version=%s", project_id, final_vid)
                return _result_payload(
                    ok=True,
                    code="reconciled",
                    project_id=project_id,
                    version_id=final_vid,
                    final_version_id=final_vid,
                    sha256=actual_sha,
                    byte_size=actual_size,
                    imported=False,
                    deduped=True,
                    receipt_id=receipt_id,
                    imported_at=now_iso,
                    authorization="authorized",
                )
            if outcome == "auth_error":
                auth_name = (check_err or "auth_unknown").removeprefix("auth_")
                return _result_payload(
                    ok=False,
                    code=check_err or "auth_unknown",
                    project_id=project_id,
                    version_id=final_vid,
                    final_version_id=final_vid,
                    sha256=actual_sha,
                    byte_size=actual_size,
                    authorization=auth_name if auth_name != "timeout" else "not_determined",
                    limited=auth_name == "limited",
                )
            if outcome != "absent":
                pending_intent["status"] = "unknown"
                pending_intent["lastCheckedAt"] = now_fn().isoformat()
                _write_private_json(ledger_path, ledger)
                logger.warning("phone_film.reconcile_unknown project=%s version=%s", project_id, final_vid)
                return _result_payload(
                    ok=False,
                    code="import_outcome_unknown",
                    project_id=project_id,
                    version_id=final_vid,
                    final_version_id=final_vid,
                    sha256=actual_sha,
                    byte_size=actual_size,
                )
            # Verified absent in Photos library -> clear stale intent before proceeding.
            ledger["intents"].pop(import_key, None)
            _write_private_json(ledger_path, ledger)
            _cleanup_intent_dir(state_root, pending_intent)

        # Record durable intent BEFORE launching helper.
        intent_id = secrets.token_hex(16)
        intent_dir = state_root / INTENTS_DIRNAME / intent_id
        _ensure_private_dir(intent_dir)
        result_path = intent_dir / "result.json"
        intent_entry = {
            "intentId": intent_id,
            "projectId": project_id,
            "versionId": final_vid,
            "sha256": actual_sha,
            "byteSize": actual_size,
            "expectedFilename": expected_filename,
            "startedAt": now_fn().isoformat(),
            "status": "pending",
        }
        ledger["intents"][import_key] = intent_entry
        _write_private_json(ledger_path, ledger)

        deadline_ts = time.time() + FILM_IMPORT_TIMEOUT_SECONDS
        helper_args = [
            "--mode",
            "film-import",
            "--video",
            str(film_path),
            "--expected-size",
            str(actual_size),
            "--deadline",
            str(deadline_ts),
            "--app-lock",
            str(app_lock_path),
            "--result",
            str(result_path),
        ]
        if prompt:
            helper_args.append("--prompt")

        raw = photos_album_pull.invoke_helper(
            helper_args,
            result_path=result_path,
            build_root=build_root,
            launcher=launcher,
            timeout=FILM_IMPORT_TIMEOUT_SECONDS,
        )

        raw_code = str(raw.get("code") or "")
        raw_auth = raw.get("authorization") if isinstance(raw.get("authorization"), str) else None

        if raw.get("ok") is True and raw_auth == "authorized":
            created_lid = raw.get("localIdentifier")
            if isinstance(created_lid, str) and created_lid.strip():
                now_iso = now_fn().isoformat()
                receipt_id = secrets.token_hex(16)
                ledger["imports"][import_key] = {
                    "receiptId": receipt_id,
                    "projectId": project_id,
                    "versionId": final_vid,
                    "sha256": actual_sha,
                    "byteSize": actual_size,
                    "importedAt": now_iso,
                    "reconciled": False,
                    "assetLocalIdentifier": created_lid.strip(),
                }
                ledger["intents"].pop(import_key, None)
                _write_private_json(ledger_path, ledger)
                _cleanup_intent_dir(state_root, intent_entry)
                logger.info("phone_film.imported project=%s version=%s", project_id, final_vid)
                return _result_payload(
                    ok=True,
                    code="imported",
                    project_id=project_id,
                    version_id=final_vid,
                    final_version_id=final_vid,
                    sha256=actual_sha,
                    byte_size=actual_size,
                    imported=True,
                    deduped=False,
                    receipt_id=receipt_id,
                    imported_at=now_iso,
                    authorization="authorized",
                )

        # Definite pre-write failure: safe to clear intent so user can fix permission/env and retry.
        if raw_code in _PRE_WRITE_DEFINITE_FAILURES:
            ledger["intents"].pop(import_key, None)
            _write_private_json(ledger_path, ledger)
            _cleanup_intent_dir(state_root, intent_entry)
            logger.warning("phone_film.pre_write_failed project=%s version=%s code=%s", project_id, final_vid, raw_code)
            return _result_payload(
                ok=False,
                code=raw_code,
                project_id=project_id,
                version_id=final_vid,
                final_version_id=final_vid,
                sha256=actual_sha,
                byte_size=actual_size,
                authorization=raw_auth,
                limited=bool(raw.get("limited", raw_code == "auth_limited")),
            )

        # Uncertain outcome (crash/timeout/unreadable/readback_mismatch/import_failed):
        # keep durable intent so the next call reconciles read-only instead of blindly re-importing.
        intent_entry["status"] = "unknown"
        intent_entry["lastErrorCode"] = raw_code or "unknown"
        candidate_lid = raw.get("localIdentifier")
        if isinstance(candidate_lid, str) and candidate_lid.strip():
            intent_entry["candidateAssetId"] = candidate_lid.strip()
        ledger["intents"][import_key] = intent_entry
        _write_private_json(ledger_path, ledger)
        logger.warning("phone_film.outcome_unknown project=%s version=%s", project_id, final_vid)
        return _result_payload(
            ok=False,
            code="import_outcome_unknown",
            project_id=project_id,
            version_id=final_vid,
            final_version_id=final_vid,
            sha256=actual_sha,
            byte_size=actual_size,
            authorization=raw_auth,
            limited=bool(raw.get("limited", False)),
        )


def get_import_status(
    project_id: str,
    *,
    version_id: str | None = None,
    state_dir: str | Path | None = None,
    media_root: str | Path | None = None,
) -> JsonRecord:
    """Read privacy-clean local import status for a project's finalized film."""
    if not isinstance(project_id, str) or not film_store._SAFE_ID_RE.match(project_id):
        return {"ok": False, "code": "film_invalid", "state": "invalid", "message": _safe_message("film_invalid")}

    resolved_state_dir = _resolve_state_dir(state_dir)
    proj_err = _check_project_store(resolved_state_dir, project_id)
    if proj_err is not None:
        return {"ok": False, "code": proj_err, "projectId": project_id, "state": "error", "message": _safe_message(proj_err)}

    try:
        films = film_store.list_films(resolved_state_dir, project_id=project_id)
    except film_store.FilmStoreError as exc:
        code = exc.code if exc.code in _SAFE_CODE_MESSAGES else "films_unreadable"
        return {"ok": False, "code": code, "projectId": project_id, "state": "error", "message": _safe_message(code)}

    final_vid = films.get("finalVersionId")
    target_vid = version_id or final_vid
    ledger_path = _film_state_root(media_root) / LEDGER_FILENAME
    ledger, ledger_err = _load_import_ledger(ledger_path)
    if ledger_err is not None or ledger is None:
        return {
            "ok": False,
            "code": ledger_err or "ledger_unreadable",
            "projectId": project_id,
            "finalVersionId": final_vid,
            "state": "error",
            "message": _safe_message(ledger_err or "ledger_unreadable"),
        }

    if not isinstance(target_vid, str) or not target_vid:
        return {
            "ok": True,
            "code": "not_final",
            "projectId": project_id,
            "finalVersionId": None,
            "state": "not_final",
            "message": _safe_message("not_final"),
        }

    import_key = f"{project_id}:{target_vid}"
    rec = ledger["imports"].get(import_key)
    if isinstance(rec, dict):
        return {
            "ok": True,
            "code": "already_imported",
            "projectId": project_id,
            "versionId": target_vid,
            "finalVersionId": final_vid,
            "state": "imported",
            "receiptId": rec.get("receiptId"),
            "importedAt": rec.get("importedAt"),
            "uploaded": False,
            "albumCreated": False,
            "message": _safe_message("already_imported"),
        }
    intent = ledger["intents"].get(import_key)
    if isinstance(intent, dict):
        return {
            "ok": True,
            "code": "import_outcome_unknown",
            "projectId": project_id,
            "versionId": target_vid,
            "finalVersionId": final_vid,
            "state": "unknown",
            "uploaded": False,
            "albumCreated": False,
            "message": _safe_message("import_outcome_unknown"),
        }
    return {
        "ok": True,
        "code": "ok",
        "projectId": project_id,
        "versionId": target_vid,
        "finalVersionId": final_vid,
        "state": "not_imported",
        "uploaded": False,
        "albumCreated": False,
        "message": "当前定版成片尚未导入照片库。",
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="安全将已定版成片导入本机 Mac 照片库（不建第三种相册、不上传视频）。")
    sub = parser.add_subparsers(dest="command", required=True)

    p_imp = sub.add_parser("import", help="显式导入当前定版成片到本机照片库")
    p_imp.add_argument("--project", required=True, help="作品项目编号")
    p_imp.add_argument("--version", default=None, help="可选：显式指定定版版本号（必须等于当前 finalVersionId）")
    p_imp.add_argument("--state-dir", default=None, help="可选：Studio 状态目录")
    p_imp.add_argument("--media-root", default=None, help="可选：本地素材根目录")
    p_imp.add_argument("--confirm", action="store_true", help="显式确认写入照片库")
    p_imp.add_argument("--prompt", action="store_true", help="未授权时允许弹出系统照片权限提示")

    p_st = sub.add_parser("status", help="查看当前定版成片的本机导入回执状态")
    p_st.add_argument("--project", required=True, help="作品项目编号")
    p_st.add_argument("--version", default=None, help="可选：指定版本号")
    p_st.add_argument("--state-dir", default=None, help="可选：Studio 状态目录")
    p_st.add_argument("--media-root", default=None, help="可选：本地素材根目录")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "import":
        res = import_final(
            args.project,
            version_id=args.version,
            confirm=bool(args.confirm),
            state_dir=args.state_dir,
            media_root=args.media_root,
            prompt=bool(args.prompt),
        )
    else:
        res = get_import_status(
            args.project,
            version_id=args.version,
            state_dir=args.state_dir,
            media_root=args.media_root,
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
