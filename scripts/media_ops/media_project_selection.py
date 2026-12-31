"""Studio side of the installed Agent's first-project handoff.

The installed ``mediapilot`` Agent owns pairing, polling, receipts and the
server calls. This module implements the two Studio ports it injects:
``select_project`` turns a paired selection request into a locally confirmed
CreativeProject (existing or created) and ``stage_handoff`` records where one
verified job landed. Both persist under ``local_media_root()`` so a restarted
device finds the same project, version and job. The installed Agent uses the
local Studio inbox to collect explicit operator decisions.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
from datetime import datetime, timedelta
from contextlib import contextmanager
import fcntl
import hashlib
import json
import logging
import re
import sys
from copy import deepcopy
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

SYSTEM_ROOT = Path(__file__).resolve().parents[2]
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from bridge.openclaw_product_contract import ProductContractError, video_digest  # noqa: E402
from media import stable_json_hash, utc_now_datetime as _now, write_json_atomic, write_bytes_atomic  # noqa: E402
from runtime_paths import local_media_root  # noqa: E402
from scripts.constants import DEFAULT_STATE_DIR as DEFAULT_STATE_DIR  # noqa: E402
from studio.direct.handoff_contract import (  # noqa: E402
    RUN_RECORD_IDENTITY_KEYS,
    RUN_RECORD_SCHEMA,
    binding_from_record,
    local_file,
    read_delivered_handoff,
    read_run_record,
    run_record_path,
    selection_root,
)
from studio.project_store import ProjectStoreError  # noqa: E402

from studio.desk.bindings import (  # noqa: E402
    BindingHistory, SelectionError, binding_ref, check_expected, freeze_selection, source_plan,
)
from studio.desk.editor_choice import editor_choice  # noqa: E402
from media_ops.first_cut_gate import FirstCutPending, GateUnreadableError, read_gate  # noqa: E402

_ID = re.compile(r"[A-Za-z0-9_-]{8,160}")
_REQUEST_FIELDS = frozenset({"request_id", "public_variant_id", "public_account_id", "public_session_id",
                             "expected_work_revision", "expires_at", "revision"})
_RUN_BINDING_FIELDS = frozenset({"job_id", "device_id", "project_id", "project_revision", "confirmation_ref",
                                 "handoff_digest", "input_ref", "binding_generation"})
_PAIRS = {"jobId": "job_id", "publicVariantId": "work_id", "workRevision": "work_revision",
          "photoProjectId": "project_id", "photoProjectRevision": "project_revision",
          "catalogDigest": "catalog_digest", "confirmationRef": "confirmation_ref"}
_OPENED = {"editor_backend": "concat", "project_built": True, "opened_for_refine": True}
_HANDOFF_LINES = frozenset({"spoken", "teaching", "direct"})

ConfirmationProvider = Callable[[Mapping[str, Any]], "Mapping[str, Any] | None"]


def default_confirmation_provider(request: Mapping[str, JsonValue]) -> None:
    """Keep requests pending when a caller supplies no confirmation provider.

    A provider answers with one explicit local confirmation:
    ``{"confirmed": True, "selection_mode": "existing", "project_id": ...}`` or
    ``{"confirmed": True, "selection_mode": "created", "title": ...}``; ``None`` keeps it pending.
    """
    return None


def _write_json(path: Path, value: JsonValue) -> None:
    write_json_atomic(path, value, ensure_ascii=True, sort_keys=True, allow_nan=False, indent=None,
                      random_temp=True, fsync=True, cleanup="error")


def _read_json(path: Path) -> JsonValue:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise SelectionError("video_selection_store_invalid") from exc


_SELECTION_TTL = timedelta(hours=24)
_TAIPEI = ZoneInfo("Asia/Taipei")
_MISSING = object()
_LOGGER = logging.getLogger(__name__)
AGENT_CAPABILITY_FILENAME = "mediapilot-capabilities.json"
_AGENT_CAPABILITY_MAX_BYTES = 4096


def _installed_mediapilot_version() -> str | None:
    try:
        from importlib import metadata
        version = metadata.version("mediapilot")
    except metadata.PackageNotFoundError:
        return None
    except (ImportError, OSError, ValueError, TypeError) as exc:
        _LOGGER.warning("media_project_selection version unreadable: %s", type(exc).__name__)
        return None
    return version if isinstance(version, str) and version.strip() else None


def _record_agent_capability(root: Path) -> None:
    """Record whether the loaded mediapilot package supports RefineJournal.open_next_round."""
    mod = sys.modules.get("mediapilot.photo_refine_resume")
    if mod is None:
        return
    journal_cls = getattr(mod, "RefineJournal", None)
    supports = bool(callable(getattr(journal_cls, "open_next_round", None)))
    payload = {"version": _installed_mediapilot_version(), "open_next_round": supports}
    path = Path(root) / AGENT_CAPABILITY_FILENAME
    try:
        if path.is_file() and not path.is_symlink():
            raw = path.read_bytes()
            if len(raw) <= _AGENT_CAPABILITY_MAX_BYTES and json.loads(raw.decode("utf-8")) == payload:
                return
    except (OSError, UnicodeError, ValueError, TypeError):
        pass
    try:
        _write_json(path, payload)
    except OSError:
        return


def read_agent_capability(root: Path | None = None) -> tuple[str, str | None]:
    """Read the installed mediapilot capability probe from the selection directory.

    Returns ``(status, version)`` where ``status`` is one of:
    ``'supported'``, ``'unsupported'``, ``'absent'``, ``'unreadable'``.
    """
    base = Path(root) if root is not None else selection_root()
    path = base / AGENT_CAPABILITY_FILENAME
    try:
        if path.is_symlink():
            return "unreadable", None
        with path.open("rb") as source:
            raw = source.read(_AGENT_CAPABILITY_MAX_BYTES + 1)
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "unreadable", None
    if len(raw) > _AGENT_CAPABILITY_MAX_BYTES:
        return "unreadable", None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError):
        return "unreadable", None
    if not isinstance(data, dict):
        return "unreadable", None
    supports = data.get("open_next_round")
    version = data.get("version")
    if type(supports) is not bool:
        return "unreadable", None
    if version is not None and not isinstance(version, str):
        return "unreadable", None
    return ("supported" if supports else "unsupported"), version


def _expires_at(request: Mapping[str, JsonValue]) -> datetime:
    try:
        expires = datetime.fromisoformat(request["expires_at"].replace("Z", "+00:00"))
        if expires.tzinfo is None:
            raise ValueError("missing timezone")
        return expires
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise SelectionError("video_selection_store_invalid") from exc


@contextmanager
def _selection_lock(root: Path, name: str):
    root.mkdir(parents=True, exist_ok=True)
    with (root / name).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _selection_path(root: Path, directory: str, request_id: str) -> Path:
    if not isinstance(request_id, str) or not _ID.fullmatch(request_id):
        raise SelectionError("invalid_request")
    return root / directory / (request_id + ".json")


def _read_selection_json(path: Path) -> JsonValue:
    # A missing file is expected before a decision. A file containing JSON null is corrupt.
    try:
        with path.open(encoding="utf-8") as source:
            return json.load(source)
    except FileNotFoundError:
        return _MISSING
    except (OSError, ValueError) as exc:
        raise SelectionError("video_selection_store_invalid") from exc


class StudioConfirmationStore:
    """Durable local inbox and immutable operator decisions, keyed by request ID."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _read_pending(self, path: Path) -> JsonValue:
        item = _read_selection_json(path)
        if item is _MISSING:
            return item
        if (not isinstance(item, dict) or item.keys() - {"expectedBinding"} != _REQUEST_FIELDS
                or item["request_id"] != path.stem
                or not all(isinstance(item[key], str) and _ID.fullmatch(item[key])
                           for key in ("request_id", "public_variant_id", "public_account_id", "public_session_id"))
                or not all(type(item[key]) is int and item[key] > 0
                           for key in ("expected_work_revision", "revision"))):
            raise SelectionError("video_selection_store_invalid")
        _expires_at(item)
        return item

    def _decision_path(self, request_id: str) -> Path:
        return _selection_path(self.root, "confirmations", request_id)

    @staticmethod
    def _valid_decision(decision: JsonValue) -> bool:
        if not isinstance(decision, dict) or decision.get("confirmed") is not True:
            return False
        keys = decision.keys() - {"selectionRevision", "projectRevision", "expectedBinding", "editor", "takes"}
        mode = decision.get("selection_mode")
        if mode == "existing":
            project_id = decision.get("project_id")
            return (keys == {"confirmed", "selection_mode", "project_id"}
                    and isinstance(project_id, str) and bool(_ID.fullmatch(project_id)))
        if mode == "created":
            title = decision.get("title")
            return (keys == {"confirmed", "selection_mode", "title"}
                    and isinstance(title, str) and 0 < len(title.strip()) <= 120)
        return False

    def _read_decision(self, request_id: str) -> JsonValue:
        decision = _read_selection_json(self._decision_path(request_id))
        if decision is not _MISSING and not self._valid_decision(decision):
            raise SelectionError("video_selection_store_invalid")
        return decision

    def provider(self, request: Mapping[str, JsonValue]) -> Mapping[str, JsonValue] | None:
        request_id = request["request_id"]
        path = _selection_path(self.root, "pending", request_id)
        with _selection_lock(self.root, ".confirmation.lock"):
            saved = self._read_pending(path)
            if saved is not _MISSING and saved != request:
                raise SelectionError("video_identity_stale")
            if saved is _MISSING:
                _write_json(path, dict(request))
            decision = self._read_decision(request_id)
            return None if decision is _MISSING else decision

    def list_pending(self) -> list[JsonRecord]:
        return self._cards(pending_only=True)

    def list_cards(self) -> list[JsonRecord]:
        """History for the desk. The original HTTP inbox still lists actionable requests only."""
        return self._cards(pending_only=False)

    def _cards(self, *, pending_only):
        directory = self.root / "pending"
        try:
            paths = sorted(directory.iterdir())
        except FileNotFoundError:
            return []
        now = _now()
        items = []
        for path in paths:
            if path.suffix != ".json":
                continue
            item = self._read_pending(path)
            if item is _MISSING:
                continue
            expires = _expires_at(item)
            decided = self._read_decision(item["request_id"]) is not _MISSING
            if pending_only and (expires <= now or decided):
                continue
            card = {
                "requestId": item["request_id"],
                "workRevision": item["expected_work_revision"],
                "expiresAt": expires.isoformat(),
                "defaultTitle": (expires - _SELECTION_TTL).astimezone(_TAIPEI).strftime("策划台作品 %m-%d %H:%M"),
            }
            if not pending_only:
                card["selectionRevision"] = item["revision"]
                card["cardState"] = "awaitingAck" if decided else "pending"
                if expires <= now:
                    card["cardState"] = "expired"
                if item.get("expectedBinding"):
                    card["expectedBinding"] = item["expectedBinding"]
                saved = _read_selection_json(self.root / "requests" / path.name)
                if saved is not _MISSING:
                    if not isinstance(saved, dict) or not isinstance(saved.get("selection"), dict):
                        raise SelectionError("video_selection_store_invalid")
                    chosen = saved["selection"]
                    history = BindingHistory(self.root, item, chosen["device_id"])
                    receipt = history.receipts.get(item["request_id"])
                    card["projectId"] = chosen["project_id"]
                    if receipt:
                        card.update(receipt, cardState="confirmed")
            items.append(card)
        # Every request has the same TTL, so expiry and submission sort alike.
        return sorted(items, key=lambda item: datetime.fromisoformat(item["expiresAt"]), reverse=True)

    def submit(self, request_id: str, decision: JsonRecord) -> None:
        path = _selection_path(self.root, "pending", request_id)
        with _selection_lock(self.root, ".confirmation.lock"):
            request = self._read_pending(path)
            if request is _MISSING:
                raise SelectionError("video_selection_missing")
            if _now() >= _expires_at(request):
                raise SelectionError("video_selection_expired")
            if not self._valid_decision(decision):
                raise SelectionError("invalid_request")
            _check_decision(request, decision)
            previous = self._read_decision(request_id)
            if previous is not _MISSING and previous != decision:
                raise SelectionError("video_identity_stale")
            if previous is _MISSING:
                _write_json(self._decision_path(request_id), decision)

    def project_source(self, project_id: str) -> JsonRecord | None:
        try:
            paths = sorted((self.root / "requests").iterdir())
        except FileNotFoundError:
            return None
        matches = []
        for path in paths:
            if path.suffix != ".json":
                continue
            saved = _read_selection_json(path)
            if not isinstance(saved, dict) or not isinstance(saved.get("selection"), dict):
                raise SelectionError("video_selection_store_invalid")
            selection = saved["selection"]
            if selection.get("project_id") == project_id:
                if saved.get("frozen", {}).get("expectedBinding"):
                    history = BindingHistory(self.root, saved["request"], selection["device_id"])
                    if selection["request_id"] not in history.receipts:
                        continue
                try:
                    revision = selection["expected_work_revision"]
                    if type(revision) is not int or revision < 1:
                        raise ValueError("invalid revision")
                    confirmed = datetime.fromisoformat(selection["confirmed_at"])
                    if confirmed.tzinfo is None:
                        raise ValueError("missing timezone")
                except (KeyError, TypeError, ValueError) as exc:
                    raise SelectionError("video_selection_store_invalid") from exc
                matches.append((confirmed, revision))
        return {"workRevision": max(matches)[1]} if matches else None


def _check_decision(request, decision):
    revision = decision.get("selectionRevision", request["revision"])
    if type(revision) is not int or revision != request["revision"]:
        raise SelectionError("video_identity_stale")
    if "expectedBinding" in decision:
        check_expected(decision["expectedBinding"], request.get("expectedBinding"))


class StudioSelectionPort:
    """The ``StudioPort`` the installed Agent calls; Media and render are not involved."""

    def __init__(self, store, *, device_id: str, workspace: Path, confirm: ConfirmationProvider | None = None,
                 media_root: Path | None = None, on_handoff: Callable | None = None) -> None:
        self.store = store
        self.device_id = device_id
        self.workspace = Path(workspace).expanduser().resolve()
        self.confirm = confirm or default_confirmation_provider
        self.on_handoff = on_handoff
        self.media = local_media_root(media_root)
        self.root = selection_root(self.media)
        _record_agent_capability(self.root)

    def _request_path(self, request_id: str) -> Path:
        return _selection_path(self.root, "requests", request_id)

    def _project(self, project_id: str) -> JsonRecord:
        try:
            return self.store.get_project(project_id)
        except ProjectStoreError as exc:
            raise SelectionError("video_identity_stale") from exc

    def _create_project(self, request_id: str, title: JsonValue) -> JsonRecord:
        if not isinstance(title, str) or not title.strip():
            raise SelectionError("invalid_request")
        folder = self.media / "p1a-projects" / request_id
        folder.mkdir(parents=True, exist_ok=True)
        # A crash between creating the project and saving the selection must not create a second one.
        for known in self.store.list_projects():
            try:
                if self.store.local_workspace_path(known["id"]).resolve() == folder.resolve():
                    return known
            except ProjectStoreError:
                continue
        try:
            return self.store.create_project(title=title.strip(), local_workspace=str(folder))
        except ProjectStoreError as exc:
            raise SelectionError("invalid_request") from exc

    def current_binding(self, request):
        return BindingHistory(self.root, request, self.device_id).current

    def _check_refining(self, history):
        if history.job_id is None:
            return
        key = hashlib.sha256(history.job_id.encode()).hexdigest()[:32]
        directory = self.workspace / "runs" / key
        if any((directory / name).exists() for name in
               ("studio-refine-opening.json", "studio-refine.json", "video-refine.json")):
            # An in-flight project belongs to the original job, including after restart.
            raise SelectionError("video_identity_stale")

    def _workspace(self, project_id):
        try:
            folder = self.store.local_workspace_path(project_id).resolve()
        except ProjectStoreError as exc:
            raise SelectionError("video_source_unavailable") from exc
        if not folder.is_relative_to(self.media) or not self.workspace.is_relative_to(self.media):
            raise SelectionError("video_identity_stale")
        return folder

    def _choice(self, project_id, **options):
        try:
            return editor_choice(self.store, project_id, **options)
        except ProjectStoreError as exc:
            code = "video_identity_stale" if exc.code == "revision_conflict" else exc.code
            raise SelectionError(code) from exc

    def _prepare(self, request, decision, current):
        if not StudioConfirmationStore._valid_decision(decision):
            raise SelectionError("invalid_request")
        _check_decision(request, decision)
        if _now() >= _expires_at(request):
            raise SelectionError("video_selection_expired")
        expected = decision.get("expectedBinding", request.get("expectedBinding"))
        check_expected(expected, current)
        created = decision["selection_mode"] == "created"
        if current and (created or decision["project_id"] != current["projectId"]):
            raise SelectionError("video_identity_stale")
        if created:
            folder = self.media / "p1a-projects" / request["request_id"]
            if (folder.resolve() != folder or not self.workspace.is_relative_to(self.media)
                    or decision.get("editor", "concat") != "concat"):
                raise SelectionError("video_identity_stale")
        else:
            project = self._project(decision["project_id"])
            folder = self._workspace(project["id"])
            if current and project["revision"] <= current["projectRevision"]:
                raise SelectionError("video_identity_stale")
        revision = 1 if created else project["revision"]
        expected_revision = decision.get("projectRevision", revision)
        if type(expected_revision) is not int or expected_revision != revision:
            raise SelectionError("video_identity_stale")
        takes = decision.get("takes")
        if "takes" in decision and not isinstance(takes, list):
            raise SelectionError("video_source_unavailable")
        if created and takes == [] and not folder.exists() and not folder.is_symlink():
            empty = dict(takes=[], extras={}, hashes={})
            sources = dict(empty, sourceDigest="sha256:" + stable_json_hash(empty))
        else:
            sources = freeze_selection(folder, takes, state_dir=self.store.state_dir)
        if created:
            project = self._create_project(request["request_id"], decision["title"])
        choice = self._choice(project["id"], created=created)
        if (decision.get("editor", choice["editor"]) != choice["editor"]
                or self._project(project["id"])["revision"] != revision):
            raise SelectionError("video_identity_stale")
        return project, dict(expectedBinding=expected, selectionRevision=request["revision"],
                             projectRoot=folder.relative_to(self.media).as_posix(), choice=choice,
                             explicitTakes="takes" in decision, sources=sources)

    def _confirmed(self, request, decision, project):
        confirmed_at = _now()
        if confirmed_at >= _expires_at(request):
            raise SelectionError("video_selection_expired")
        # The installed Agent validates the exact key set. Local evidence stays in the journal.
        return {**{key: request[key] for key in ("request_id", "public_variant_id", "public_account_id",
                                                  "public_session_id", "expected_work_revision")},
                "device_id": self.device_id, "project_id": project["id"], "project_revision": project["revision"],
                "selection_mode": decision["selection_mode"], "confirmed_at": confirmed_at.isoformat()}

    def select_project(self, request: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
        if (not isinstance(request, Mapping) or request.keys() - {"expectedBinding"} != _REQUEST_FIELDS
                or any(type(request[k]) is not int or request[k] < 1 for k in ("revision", "expected_work_revision"))):
            raise SelectionError("invalid_request")
        path = self._request_path(request["request_id"])
        with _selection_lock(self.root, ".selection.lock"):
            saved = _read_selection_json(path)
            if saved is not _MISSING:
                if not isinstance(saved, dict) or not isinstance(saved.get("selection"), dict):
                    raise SelectionError("video_selection_store_invalid")
                if saved.get("request") != dict(request) or saved["selection"].get("device_id") != self.device_id:
                    raise SelectionError("video_identity_stale")
                return {"status": "confirmed", "local_selection": dict(saved["selection"])}
            history = BindingHistory(self.root, request, self.device_id)
            current = history.current
            local = dict(request)
            # Device requests omit expectedBinding. Capture it on first presentation, so
            # another delivery cannot silently change the target of an open card.
            if current:
                local.setdefault("expectedBinding", binding_ref(current))
            check_expected(local.get("expectedBinding"), current)
            decision = self.confirm(deepcopy(local))
            if decision is None or decision == {"status": "pending"}:
                return {"status": "pending"}
            self._check_refining(history)
            project, frozen = self._prepare(local, decision, current)
            selection = self._confirmed(request, decision, project)
            _write_json(path, {"request": dict(request), "selection": selection, "frozen": frozen})
            return {"status": "confirmed", "local_selection": selection}

    def _checked_input(self, descriptor: Mapping[str, JsonValue], input_ref: str) -> tuple[str, Mapping[str, JsonValue]]:
        try:
            identity, mx = descriptor["identity"], descriptor["mxHandoff"]
            mx_identity = mx["identity"]
            job_id = identity["jobId"]
            if (descriptor.get("scope") != "video_handoff_v1" or not isinstance(mx.get("script"), str)
                    or not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", job_id)
                    or input_ref != f"video-inputs/{job_id}/video.json"
                    or any(identity[key] != mx_identity[value] for key, value in _PAIRS.items())
                    or video_digest({k: v for k, v in mx.items() if k != "handoff_digest"}) != mx["handoff_digest"]):
                raise SelectionError("video_identity_stale")
            folder = (self.workspace / "video-inputs" / job_id).resolve()
            if (not folder.is_relative_to(self.workspace) or _read_json(folder / "handoff.json") != mx
                    or _read_json(folder / "video.json") != descriptor):
                raise SelectionError("video_identity_stale")
        except SelectionError:
            raise
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise SelectionError("invalid_request") from exc
        return job_id, mx

    def stage_handoff(self, descriptor: Mapping[str, JsonValue], input_ref: str, local_selection: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
        with _selection_lock(self.root, ".selection.lock"):
            result, event = self._stage(descriptor, input_ref, local_selection)
        if event and self.on_handoff:
            self.on_handoff(event)
        return result

    def _stage(self, descriptor, input_ref, local_selection):
        selection = dict(local_selection) if isinstance(local_selection, Mapping) else {}
        saved = _read_selection_json(self._request_path(selection.get("request_id")))
        if saved is _MISSING:
            raise SelectionError("video_selection_missing")
        if not isinstance(saved, dict) or not isinstance(saved.get("frozen"), dict):
            raise SelectionError("video_selection_store_invalid")
        if saved.get("selection") != selection:
            raise SelectionError("video_identity_stale")
        request, frozen = saved["request"], saved["frozen"]
        history = BindingHistory(self.root, request, self.device_id)
        if selection["request_id"] not in history.receipts and _now() >= _expires_at(request):
            raise SelectionError("video_selection_expired")
        if selection["device_id"] != self.device_id:
            raise SelectionError("video_identity_stale")
        job_id, mx = self._checked_input(descriptor, input_ref)
        identity = descriptor["identity"]
        project = self._project(selection["project_id"])
        generation = descriptor.get("binding_generation")
        if (identity["photoProjectId"] != selection["project_id"] or project["revision"] != selection["project_revision"]
                or identity["photoProjectRevision"] != selection["project_revision"]
                or identity["publicVariantId"] != selection["public_variant_id"]
                or descriptor.get("public_account_id") != selection["public_account_id"]
                or type(identity["photoProjectRevision"]) is not int
                or type(identity["workRevision"]) is not int or identity["workRevision"] < selection["expected_work_revision"]
                or type(generation) is not int or generation < 1 or not isinstance(descriptor.get("binding_id"), str)
                or not _ID.fullmatch(descriptor["binding_id"])):
            raise SelectionError("video_identity_stale")
        project_root = self._workspace(project["id"])
        if (project_root.relative_to(self.media).as_posix() != frozen["projectRoot"]
                or self._choice(project["id"], require_saved=True) != frozen["choice"]
                or frozen["selectionRevision"] != request["revision"]):
            raise SelectionError("video_identity_stale")
        inputs = frozen["sources"]
        line = descriptor.get("line")
        valid_line = line if isinstance(line, str) and line in _HANDOFF_LINES else None
        if not inputs["takes"] and valid_line != "direct":
            raise SelectionError("video_source_unavailable", "这件要用录像，去制作台选一段")
        sources, steps = source_plan(project_root, inputs["takes"] if frozen["explicitTakes"] else None,
                                     state_dir=self.store.state_dir, frozen=inputs)
        binding = dict(bindingId=descriptor["binding_id"], bindingGeneration=generation,
                       projectId=project["id"], projectRevision=project["revision"],
                       sourceDigest=inputs["sourceDigest"])
        record = {
            "schema": RUN_RECORD_SCHEMA, "job_id": job_id, "device_id": self.device_id,
            "project_id": selection["project_id"], "project_revision": selection["project_revision"],
            "binding_id": descriptor["binding_id"], "binding_generation": generation,
            "confirmation_ref": identity["confirmationRef"], "handoff_digest": mx["handoff_digest"],
            "input_ref": input_ref, "catalog_digest": identity["catalogDigest"], "identity": dict(mx["identity"]),
            "workspace_ref": self.workspace.relative_to(self.media).as_posix(),
            "project_root_ref": project_root.relative_to(self.media).as_posix(),
            "source_refs": sources, "steps": steps, "candidate_ref": "candidate.json",
            "request_id": selection["request_id"], "delivered_at": _now().isoformat(),
        }
        existing = read_run_record(self.root, job_id)
        if existing is not None:
            if {k: existing[k] for k in RUN_RECORD_IDENTITY_KEYS} != {k: record[k] for k in RUN_RECORD_IDENTITY_KEYS}:
                raise SelectionError("idempotency_conflict")
        elif run_record_path(self.root, job_id).exists():
            raise SelectionError("video_selection_store_invalid")
        history.check(selection["request_id"], frozen["expectedBinding"], binding)
        if selection["request_id"] not in history.receipts:
            self._check_refining(history)
        event_path = self.root / "handoffs" / run_record_path(self.root, job_id).name
        event = dict(jobId=job_id, requestId=selection["request_id"], binding=binding,
                     editor=frozen["choice"]["editor"], takes=inputs["takes"],
                     scriptDigest=video_digest({"script": mx["script"]}))
        prior = _read_selection_json(event_path)
        if prior is not _MISSING and prior != event:
            raise SelectionError("video_selection_store_invalid")
        if existing is None:
            _write_json(run_record_path(self.root, job_id), record)
        history.commit(selection["request_id"], binding, job_id)
        if prior is _MISSING:
            _write_json(event_path, event)
        return {key: record[key] for key in _RUN_BINDING_FIELDS}, event if prior is _MISSING else None

    def _refine_run(self, identity: Mapping[str, JsonValue]):
        if not isinstance(identity, Mapping) or identity.get("device_id") != self.device_id:
            raise SelectionError("video_identity_stale")
        job = identity.get("job_id")
        record = read_run_record(self.root, job)
        if record is None and isinstance(job, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", job):
            if not run_record_path(self.root, job).exists():
                return None
        if not record or record["device_id"] != self.device_id:
            raise SelectionError("video_identity_stale")
        ctx = delivered_context(self.store, record["project_id"], identity.get("video_identity"), media=self.media)
        run = RefineRun(ctx)
        if video_digest(run.identity) != video_digest(dict(identity)) or ctx["workspace"] != self.workspace:
            raise SelectionError("video_identity_stale")
        return run

    def _check_first_cut_gate(self, run: RefineRun) -> None:
        job_id = run.identity["job_id"]
        event_path = self.root / "handoffs" / run_record_path(self.root, job_id).name
        if not event_path.exists() and not event_path.is_symlink():
            return
        if run.project_root is not None:
            suggestions = Path(run.project_root) / "ai-analysis" / "edit_suggestions.json"
            if suggestions.is_file():
                return
        native = run.directory / "native-suggest.json"
        if native.is_file():
            return
        try:
            gate = read_gate(self.root, job_id)
        except GateUnreadableError as exc:
            raise FirstCutPending("first_cut_gate_unreadable", unreadable=True) from exc
        if gate is None or gate["state"] != "release":
            raise FirstCutPending(gate["state"] if gate else "waiting_first_cut")

    def refine_status(self, job_identity: Mapping[str, JsonValue]) -> Mapping[str, JsonValue] | None:
        _record_agent_capability(self.root)
        try:
            run = self._refine_run(job_identity)
            if run is None:
                return None
            if not run.path.exists() and not run.path.is_symlink() and not run._has_open_intent():
                self._check_first_cut_gate(run)
                return None
            with run.locked():
                if self._refine_run(job_identity) is None:
                    raise SelectionError("video_identity_stale")
                state = run.read()
                if state is None:
                    raise SelectionError("video_refine_evidence_rejected")
                evidence = {key: state[key] for key in ("identity", "handoff_digest", "opened")}
                return {"identity": run.identity, **_OPENED, "evidence_digest": video_digest(evidence)}
        except (SelectionError, OSError) as exc:
            from importlib import import_module
            RemoteError = import_module("mediapilot.remote_client").RemoteError
            raise RemoteError(getattr(exc, "code", "video_refine_evidence_rejected")) from exc

    def read_refined_candidate(self, job_identity: Mapping[str, JsonValue], version_id=None) -> Mapping[str, JsonValue] | None:
        _record_agent_capability(self.root)
        try:
            run = self._refine_run(job_identity)
            if run is None:
                return None
            if not run.path.exists() and not run.path.is_symlink() and not run._has_open_intent():
                return None
            with run.locked():
                if self._refine_run(job_identity) is None:
                    raise SelectionError("video_identity_stale")
                state = run.read()
                if state is None:
                    raise SelectionError("video_refine_evidence_rejected")
                receipt = run.authorized_receipt(state, version_id)
                return {"identity": run.identity, **receipt} if receipt else None
        except (SelectionError, OSError) as exc:
            from importlib import import_module
            RemoteError = import_module("mediapilot.remote_client").RemoteError
            raise RemoteError(getattr(exc, "code", "video_refine_candidate_changed")) from exc


def delivered_context(store, project_id, identity, *, media=None):
    """Resolve one delivered job. A caller-supplied identity only selects and compares."""
    media = local_media_root(media)
    job = identity.get("jobId") if isinstance(identity, Mapping) else None
    journal = selection_root(media)
    record = read_run_record(journal, job)
    if record is None or record["project_id"] != project_id:
        raise SelectionError("video_identity_stale")
    ctx = read_delivered_handoff(store, project_id, device_id=record["device_id"], job_id=job,
                                root=journal, media_root=media)
    if ctx is None or video_digest(ctx["identity"]) != video_digest(dict(identity)):
        raise SelectionError("video_identity_stale")
    if ctx["run_record"] != record:
        raise SelectionError("video_identity_stale")
    return ctx


class RefineRun:
    """The single handoff between Photo, Studio and the installed Agent for one run."""

    def __init__(self, ctx):
        record = ctx["run_record"]
        self.workspace = ctx["workspace"]
        self.project_root = ctx.get("root")
        self.identity = {
            "job_id": record["job_id"], "device_id": record["device_id"],
            "binding_id": record["binding_id"], "binding_generation": record["binding_generation"],
            "public_account_id": ctx["descriptor"]["public_account_id"], "video_identity": ctx["identity"],
        }
        key = hashlib.sha256(record["job_id"].encode()).hexdigest()[:32]
        self.directory = (self.workspace / "runs" / key).resolve()
        if self.directory != self.workspace / "runs" / key:
            raise SelectionError("video_identity_stale")
        self.path = self.directory / "studio-refine.json"
        self.opening_path = self.directory / "studio-refine-opening.json"
        self.handoff_digest = record["handoff_digest"]

    def _has_open_intent(self):
        paths = (self.opening_path, self.directory / "video-refine.json")
        return any(path.exists() or path.is_symlink() for path in paths)

    def _begin_open(self):
        _write_json(self.opening_path, {"identity": self.identity, "handoff_digest": self.handoff_digest})

    def _clear_open_intent(self):
        self.opening_path.unlink(missing_ok=True)

    def read(self):
        state = _read_json(self.path)
        if state is None and not self.path.exists() and not self.path.is_symlink():
            return None
        if (not isinstance(state, dict) or state.get("identity") != self.identity
                or state.get("handoff_digest") != self.handoff_digest or not isinstance(state.get("opened"), dict)):
            raise SelectionError("video_refine_evidence_rejected")
        opened = state["opened"]
        if (opened.get("editor_backend") != "concat" or opened.get("project_built") is not True
                or opened.get("opened_for_refine") is not True):
            raise SelectionError("video_refine_evidence_rejected")
        self.project_directory(state)
        return state

    @contextmanager
    def locked(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "studio-refine.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def project_directory(self, state):
        project = local_file(self.workspace, state["opened"].get("project_ref"))
        if project is None or project != self.directory / "editor/concat-project/concat.json":
            raise SelectionError("video_refine_evidence_rejected")
        return project.parent.parent

    def record_opened(self, project, opened, source_sha256):
        manifest = (project / "concat.json").resolve()
        if (manifest != self.directory / "editor/concat-project/concat.json"
                or not manifest.is_file() or opened.get("editor_backend") != "concat" or opened.get("opened") is not True):
            raise SelectionError("video_refine_evidence_rejected")
        state = {"identity": self.identity, "handoff_digest": self.handoff_digest,
                 "opened": {**_OPENED, "project_ref": manifest.relative_to(self.workspace).as_posix(),
                            "source_sha256": source_sha256}}
        _write_json(self.path, state)

    @staticmethod
    def digest_file(path):
        with path.open("rb") as stream:
            return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()

    def candidate_receipt(self, state):
        receipt = state.get("candidate")
        if not isinstance(receipt, dict) or set(receipt) != {"candidate_ref", "candidate_sha256", "preview_ref", "preview_sha256"}:
            raise SelectionError("video_refine_candidate_changed")
        for kind in ("candidate", "preview"):
            path = local_file(self.workspace, receipt[kind + "_ref"])
            if path is None or not path.is_relative_to(self.directory) or self.digest_file(path) != receipt[kind + "_sha256"]:
                raise SelectionError("video_refine_candidate_changed")
        return receipt

    def _version(self, state, version_id):
        versions = state.get("versions", {})
        if not isinstance(versions, dict):
            raise SelectionError("video_refine_candidate_changed")
        if not isinstance(version_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", version_id):
            raise SelectionError("video_identity_stale")
        entry = versions.get(version_id)
        if version_id in versions and (not isinstance(entry, dict) or "candidate" not in entry):
            raise SelectionError("video_refine_candidate_changed")
        return entry

    def authorized_receipt(self, state, version_id=None):
        # The installed Agent polls by job. Only a local approval selects a version,
        # never insertion order or a version supplied by the caller.
        approved = state.get("authorizedVersion")
        if version_id is not None and version_id != approved:
            raise SelectionError("video_identity_stale")
        if approved is None:
            if "versions" in state or "candidate" not in state:
                return None
            return self.candidate_receipt(state)  # Original single-return workflow.
        entry = self._version(state, approved)
        if entry is None:
            raise SelectionError("video_refine_candidate_changed")
        receipt = self.candidate_receipt(entry)
        folder = self._version_folder(approved)
        if any((self.workspace / receipt[k]).parent != folder for k in ("candidate_ref", "preview_ref")):
            raise SelectionError("video_refine_candidate_changed")
        return receipt

    def _version_folder(self, version_id):
        folder = self.directory / "versions" / hashlib.sha256(version_id.encode()).hexdigest()
        if folder.resolve() != folder:
            raise SelectionError("video_refine_candidate_rejected")
        return folder

    def pin_version(self, version_id, check_current):
        """Grant the Agent access to one verified version after the caller checks approval."""
        with self.locked():
            check_current()
            state = self.read()
            if state is None or self._version(state, version_id) is None:
                raise SelectionError("video_identity_stale")
            state["authorizedVersion"] = version_id
            receipt = self.authorized_receipt(state, version_id)
            _write_json(self.path, state)
            return receipt

    def pin_candidate(self, payload, video, check_current, *, version_id=None):
        with self.locked():
            check_current()
            state = self.read()
            if state is None:
                raise SelectionError("video_refine_evidence_rejected")
            if not video.resolve().is_relative_to(self.directory) or video.is_symlink():
                raise SelectionError("video_refine_candidate_rejected")
            export_digest = self.digest_file(video)
            entry = state if version_id is None else self._version(state, version_id)
            if entry is not None and "candidate" in entry:
                if entry.get("export_sha256") != export_digest:
                    raise SelectionError("video_refine_candidate_changed")
                receipt = self.candidate_receipt(entry)
                if version_id is not None:
                    preview = local_file(self.workspace, payload["preview_ref"])
                    if preview != video.parent / "preview.mp4" or self.digest_file(preview) != receipt["preview_sha256"]:
                        raise SelectionError("video_refine_candidate_changed")
                return _read_json(self.workspace / receipt["candidate_ref"])
            preview = local_file(self.workspace, payload["preview_ref"])
            if preview is None or preview != video.parent / "preview.mp4":
                raise SelectionError("video_refine_candidate_rejected")
            identity = {"identity": self.identity, "export_sha256": export_digest}
            if version_id is not None:
                identity["versionId"] = version_id
                entry = state.setdefault("versions", {}).setdefault(version_id, {})
                folder = self._version_folder(version_id)
                if preview.stat().st_size > 20 * 1024**2:
                    raise SelectionError("video_refine_candidate_rejected")
                target = folder / "preview.mp4"
                write_bytes_atomic(target, preview.read_bytes(), random_temp=True, fsync=True)
                preview = target
            candidate = preview.parent / "verified-candidate.json"
            # Studio's EDL digest is local metadata; the uploader has a closed payload shape.
            wire = dict(candidate=deepcopy(payload["candidate"]), progress=payload["progress"],
                        preview_ref=preview.relative_to(self.workspace).as_posix())
            candidate_id = video_digest(identity)
            wire["candidate"]["publicCandidateId"] = "candidate_" + candidate_id.removeprefix("sha256:")[:32]
            wire["candidate"]["preview"]["artifact"] = None  # Agent supplies the server-scoped reference.
            wire["candidate"].pop("candidateDigest", None)
            wire["candidate"]["candidateDigest"] = video_digest(wire["candidate"])
            _write_json(candidate, wire)
            entry["candidate"] = {"candidate_ref": candidate.relative_to(self.workspace).as_posix(),
                                  "candidate_sha256": self.digest_file(candidate),
                                  "preview_ref": wire["preview_ref"], "preview_sha256": self.digest_file(preview)}
            entry["export_sha256"] = export_digest
            _write_json(self.path, state)
            return {**payload, **wire}


def resolve_run_binding(run_binding: Mapping[str, JsonValue], *, store, device_id: str, media_root: Path | None = None) -> JsonRecord:
    """Binding for ``PhotoNodeRegistry``, read from the delivered record of exactly this job."""
    media = local_media_root(media_root)
    record = read_run_record(selection_root(media), run_binding.get("job_id") if isinstance(run_binding, Mapping) else None)
    if (record is None or record["device_id"] != device_id or run_binding.keys() != _RUN_BINDING_FIELDS
            or any(run_binding[key] != record[key] for key in _RUN_BINDING_FIELDS)):
        raise ProductContractError("photo_binding_rejected")
    return binding_from_record(record, store.path, media)
