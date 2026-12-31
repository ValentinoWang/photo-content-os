#!/usr/bin/env python3
"""Versioned local CreativeProject store with block locks and safe projections."""
from __future__ import annotations

import copy, difflib, hashlib, json, os, re, secrets, threading, urllib.parse
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping
from scripts.media import write_text_atomic
from studio._project_paths import ProjectStoreError
from studio.work_trash import WorkTrash
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from typing import BinaryIO, Literal, NotRequired, Sequence, TypedDict

    class DocumentBlock(TypedDict):
        id: str
        title: str
        body: str
        locked: bool
        link: NotRequired[JsonRecord | None]


    class DocumentHistory(TypedDict):
        version: int
        created_at: str
        reason: str
        actor: str
        digest: str
        consumer_surface_digest: str
        blocks: list[DocumentBlock]


    class DocumentIdentity(TypedDict):
        document_version: int
        consumed_at: NotRequired[str]
        consumer_surface_digest: str


    class Delivery(TypedDict, total=False):
        state: Literal["stale", "not_started"]
        stale: bool
        stale_reason: str
        stale_sources: list[JsonRecord]
        consumed_inputs: dict[str, DocumentIdentity]
        artifacts: list[JsonRecord]

    class ProjectDocument(TypedDict):
        name: str
        label: str
        version: int
        state: Literal["draft", "stale"]
        stale: bool
        stale_reason: str
        stale_sources: list[JsonRecord]
        consumed_inputs: dict[str, DocumentIdentity]
        blocks: list[DocumentBlock]
        history: list[DocumentHistory]
        authority_bridge: NotRequired[JsonRecord]


    class InboxConfirmation(TypedDict):
        confirmation_id: str
        status: Literal["confirmed"]
        plan_digest: str
        batch_id: str
        target_project_id: str
        media_ids: list[str]
        confirmed_at: str


    class PublicationInput(TypedDict, total=False):
        publishedAt: str
        links: list[str]
        metrics: dict[str, int]
        reviewConclusion: str
        nextConstraint: str


    class Publication(TypedDict):
        state: Literal["published", "reviewed", "not_published"]
        published_at: str | None
        links: list[str]
        metrics: dict[str, int]
        review_conclusion: NotRequired[str]
        next_constraint: NotRequired[str]
        reviewed_at: NotRequired[str]
        snapshot_id: NotRequired[str]
        snapshot_version: NotRequired[int]
        snapshot_digest: NotRequired[str]


    class PublicationSnapshot(Publication):
        account: str
        platform: str
        project_revision: int

    class LegacyReview(TypedDict, total=False):
        state: Literal["published", "reviewed", "not_published"]
        published_at: str | None
        links: list[str]
        metrics: dict[str, int]
        snapshot_version: int
        account: str
        platform: str
        snapshot_id: str
        snapshot_digest: str
        review_conclusion: str
        next_constraint: str
        reviewed_at: str

    AuditDetail = Mapping[str, JsonValue | list[str]]
    EditableField = Literal["title", "platform", "account", "status"]

    class AuditEntry(TypedDict):
        id: str
        at: str
        actor: str
        action: str
        detail: AuditDetail

    class Project(TypedDict):
        schema_version: str
        id: str
        title: str
        platform: str
        account: str
        status: NotRequired[str]
        revision: int
        created_at: str
        updated_at: str
        local_workspace: dict[str, str | bool | None]
        references: list[JsonRecord]
        assets: list[JsonRecord]
        inbox_confirmations: list[InboxConfirmation]
        documents: dict[str, ProjectDocument]
        delivery: Delivery
        publishing: Publication
        publishing_history: list[PublicationSnapshot]
        analysis: dict[str, str]
        audit: list[AuditEntry]


    class StoreSnapshot(TypedDict):
        schema_version: str
        revision: int
        projects: list[Project]


try:
    import fcntl
except ImportError:  # pragma: no cover - Windows uses msvcrt below.
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX uses fcntl above.
    msvcrt = None  # type: ignore[assignment]

if TYPE_CHECKING or __package__:
    from .constants import (
        PROJECT_STORE_SCHEMA_VERSION as SCHEMA_VERSION,
        PROJECT_SCHEMA_VERSION,
        DOCUMENT_NAMES,
        DOCUMENT_LABELS,
        DOWNSTREAM,
        PROJECT_STORE_SAFE_ID as SAFE_ID,
        PUBLISHING_METRICS,
        MAX_PUBLIC_LINKS,
        LOCAL_ABSOLUTE_PATH,
        REFERENCE_ASSET_ROLE,
        AUTHORITY_BRIDGE_SCHEMA_VERSION,
        AUTHORITY_BRIDGE_TARGETS,
        DEFAULTS,
    )
else:
    try:
        from studio.constants import (
            PROJECT_STORE_SCHEMA_VERSION as SCHEMA_VERSION,
            PROJECT_SCHEMA_VERSION,
            DOCUMENT_NAMES,
            DOCUMENT_LABELS,
            DOWNSTREAM,
            PROJECT_STORE_SAFE_ID as SAFE_ID,
            PUBLISHING_METRICS,
            MAX_PUBLIC_LINKS,
            LOCAL_ABSOLUTE_PATH,
            REFERENCE_ASSET_ROLE,
            AUTHORITY_BRIDGE_SCHEMA_VERSION,
            AUTHORITY_BRIDGE_TARGETS,
            DEFAULTS,
        )
    except ImportError:
        from constants import (
            PROJECT_STORE_SCHEMA_VERSION as SCHEMA_VERSION,
            PROJECT_SCHEMA_VERSION,
            DOCUMENT_NAMES,
            DOCUMENT_LABELS,
            DOWNSTREAM,
            PROJECT_STORE_SAFE_ID as SAFE_ID,
            PUBLISHING_METRICS,
            MAX_PUBLIC_LINKS,
            LOCAL_ABSOLUTE_PATH,
            REFERENCE_ASSET_ROLE,
            AUTHORITY_BRIDGE_SCHEMA_VERSION,
            AUTHORITY_BRIDGE_TARGETS,
            DEFAULTS,
        )

_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()

# Semantic baseline: scripts/media.py's utc_now_z() (TF-09) -- byte-identical
# to this function. Kept as its own definition rather than importing across the
# studio/ <-> scripts/ boundary: studio/server.py adds scripts/ to sys.path before
# importing this module, but tests/test_p2_project_store.py imports it directly with
# only the repo root on sys.path, so `from media import utc_now_z` would break
# under that entrypoint without also adding path-setup here. If either producer's
# format ever needs to change, change both together.
def _now() -> str: return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
def _digest(value: str) -> str: return "sha256:" + hashlib.sha256(value.encode()).hexdigest()
def _is_digest(value: JsonValue) -> bool: return isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None
def _slug(value: str) -> str: return re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()[:28] or "project"
def _text(blocks: list[DocumentBlock]) -> str:
    parts = []
    for b in blocks:
        title = str(b.get("title") or "").strip()
        body = str(b.get("body") or "")
        rendered = (f"## {title}\n\n{body}" if title else body).rstrip()
        if rendered:
            parts.append(rendered)
    return "\n\n".join(parts).rstrip() + "\n"


def _atomic(path: Path, value: StoreSnapshot) -> None:
    write_text_atomic(path, lambda: json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                      random_temp=True, temp_prefix=path.name + ".", temp_suffix=".tmp",
                      fsync=True, cleanup='always')


def workspace_label(path: Path) -> str:
    manifest = path / "project-manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return path.name
        title = data.get("title") if isinstance(data, dict) else None
        if isinstance(title, str) and title.strip():
            return title.strip()
    return path.name


def _thread_lock(path: Path) -> threading.RLock:
    key = str(path)
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.RLock())


def _lock_file(handle: BinaryIO) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return
    if msvcrt is None:  # pragma: no cover - all supported studio platforms provide one.
        raise RuntimeError("no supported file locking primitive")
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)


def _unlock_file(handle: BinaryIO) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return
    if msvcrt is not None:  # pragma: no branch - paired with _lock_file.
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _blocks(name: str) -> list[DocumentBlock]: return [{"id": i, "title": t, "body": "", "locked": False} for i, t in DEFAULTS[name]]
def _history(version: int, blocks: list[DocumentBlock], reason: str, actor: str) -> DocumentHistory:
    snapshot = copy.deepcopy(blocks)
    canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"version": version, "created_at": _now(), "reason": reason, "actor": actor, "digest": _digest(canonical), "consumer_surface_digest": _digest(_text(snapshot)), "blocks": snapshot}


def _document_identity(document: ProjectDocument) -> DocumentIdentity:
    return {
        "document_version": int(document["version"]),
        "consumer_surface_digest": _digest(_text(document["blocks"])),
    }


def _refresh_authority_bridge(name: str, document: ProjectDocument) -> None:
    target = AUTHORITY_BRIDGE_TARGETS.get(name)
    if target is None:
        return
    identity = _document_identity(document)
    bridge = document.setdefault("authority_bridge", {})
    if not isinstance(bridge, dict):
        raise ProjectStoreError("bridge_schema_invalid", "Brief/脚本桥接元数据格式无效")
    if bridge.get("schema_version") not in {None, AUTHORITY_BRIDGE_SCHEMA_VERSION}:
        raise ProjectStoreError("bridge_schema_invalid", "Brief/脚本桥接元数据版本无效")
    if bridge.get("target_relative_path") not in {None, target}:
        raise ProjectStoreError("bridge_target_invalid", "Brief/脚本桥接目标不允许变更")
    bridge.update(
        schema_version=AUTHORITY_BRIDGE_SCHEMA_VERSION,
        authoring_authority="creative_project_store",
        target_relative_path=target,
        source_document_version=identity["document_version"],
        source_consumer_surface_digest=identity["consumer_surface_digest"],
    )
    exported_matches = (
        bridge.get("exported_source_document_version") == identity["document_version"]
        and bridge.get("exported_source_consumer_surface_digest") == identity["consumer_surface_digest"]
        and _is_digest(bridge.get("target_content_digest"))
    )
    bridge["export_state"] = "current" if exported_matches else "pending_export"
    bridge.setdefault("exported_source_document_version", None)
    bridge.setdefault("exported_source_consumer_surface_digest", None)
    bridge.setdefault("target_content_digest", None)
    bridge.setdefault("exported_at", None)


def _document(name: str) -> ProjectDocument:
    blocks = _blocks(name)
    document: ProjectDocument = {"name": name, "label": DOCUMENT_LABELS[name], "version": 1, "state": "draft", "stale": False, "stale_reason": "", "stale_sources": [], "consumed_inputs": {}, "blocks": blocks, "history": [_history(1, blocks, "project_created", "system")]}
    _refresh_authority_bridge(name, document)
    return document


def _normalize_project(project: Project) -> None:
    documents = project.get("documents")
    if not isinstance(documents, dict):
        raise ProjectStoreError("store_schema_invalid", "项目文档存储格式无效")
    for name in DOCUMENT_NAMES:
        document = documents.get(name)
        if not isinstance(document, dict) or not isinstance(document.get("blocks"), list) or not isinstance(document.get("history"), list):
            raise ProjectStoreError("store_schema_invalid", "项目文档存储格式无效")
        for history in document["history"]:
            if not isinstance(history, dict) or not isinstance(history.get("blocks"), list):
                raise ProjectStoreError("store_schema_invalid", "项目历史存储格式无效")
            history.setdefault("consumer_surface_digest", _digest(_text(history["blocks"])))
        document.setdefault("stale_sources", [])
        document.setdefault("consumed_inputs", {})
        if not isinstance(document["stale_sources"], list) or any(not isinstance(item, dict) for item in document["stale_sources"]):
            raise ProjectStoreError("store_schema_invalid", "文档过期来源格式无效")
        if not isinstance(document["consumed_inputs"], dict):
            raise ProjectStoreError("store_schema_invalid", "文档消费依据格式无效")
        _refresh_authority_bridge(name, document)
    delivery = project.setdefault("delivery", {"state": "not_started", "stale": False, "artifacts": []})
    if not isinstance(delivery, dict):
        raise ProjectStoreError("store_schema_invalid", "项目交付存储格式无效")
    delivery.setdefault("stale_sources", [])
    delivery.setdefault("consumed_inputs", {})
    if not isinstance(delivery["stale_sources"], list) or any(not isinstance(item, dict) for item in delivery["stale_sources"]):
        raise ProjectStoreError("store_schema_invalid", "交付过期来源格式无效")
    if not isinstance(delivery["consumed_inputs"], dict):
        raise ProjectStoreError("store_schema_invalid", "交付消费依据格式无效")
    publications = project.setdefault("publishing_history", [])
    if not isinstance(publications, list) or any(not isinstance(item, dict) for item in publications):
        raise ProjectStoreError("store_schema_invalid", "发布历史存储格式无效")
    references = project.setdefault("references", [])
    if not isinstance(references, list):
        raise ProjectStoreError("store_schema_invalid", "参考资料存储格式无效")
    for reference in references:
        if not isinstance(reference, dict):
            raise ProjectStoreError("store_schema_invalid", "参考资料存储格式无效")
        role = reference.setdefault("asset_role", REFERENCE_ASSET_ROLE)
        if role != REFERENCE_ASSET_ROLE:
            raise ProjectStoreError("reference_role_invalid", "references 中的资产必须保持 reference 角色")
        reference["editing_eligible"] = False
    assets = project.setdefault("assets", [])
    if not isinstance(assets, list) or any(not isinstance(item, dict) for item in assets):
        raise ProjectStoreError("store_schema_invalid", "项目素材引用存储格式无效")
    confirmations = project.setdefault("inbox_confirmations", [])
    if not isinstance(confirmations, list) or any(not isinstance(item, dict) for item in confirmations):
        raise ProjectStoreError("store_schema_invalid", "分批确认存储格式无效")


def _public(project: Project) -> Project:
    result = copy.deepcopy(project); workspace = result.get("local_workspace") or {}
    result["local_workspace"] = {"workspace_id": workspace.get("workspace_id"), "label": workspace.get("label"), "path_digest": workspace.get("path_digest"), "connected": bool(workspace.get("local_path")), "kind": "local_directory", "privacy": "local_only"}
    return result

class ProjectStore:
    def __init__(self, state_dir: Path, *, tolerate_unreadable: bool = False) -> None:
        self.state_dir = state_dir.expanduser().resolve()
        self.path = self.state_dir / "creative-projects.json"
        self.lock_path = self.state_dir / "creative-projects.lock"
        self._thread_lock = _thread_lock(self.path)
        self._snapshot: tuple[bytes, StoreSnapshot] | None = None
        self.boot_error: ProjectStoreError | None = None
        try:
            with self._mutation_lock():
                if not self.path.exists():
                    _atomic(self.path, {"schema_version": SCHEMA_VERSION, "revision": 1, "projects": []})
                self._load()
        except ProjectStoreError as exc:
            if not tolerate_unreadable:
                raise
            self.boot_error = exc
        except OSError as exc:
            if not tolerate_unreadable:
                raise
            self.boot_error = ProjectStoreError("store_unavailable", "项目存储无法读取")
            self.boot_error.__cause__ = exc

    @contextmanager
    def _mutation_lock(self) -> Iterator[None]:
        with self._thread_lock:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with self.lock_path.open("a+b") as handle:
                _lock_file(handle)
                try:
                    yield
                finally:
                    _unlock_file(handle)

    @contextmanager
    def _transaction(self) -> Iterator[StoreSnapshot]:
        with self._mutation_lock():
            raw = self._read_raw()
            data = self._parse_raw(raw)
            expected_store_revision = int(data["revision"])
            yield data
            self._save(data, expected_store_revision=expected_store_revision, expected_raw=raw)

    def _read_raw(self) -> bytes:
        try:
            return self.path.read_bytes()
        except OSError as exc:
            raise ProjectStoreError("store_unavailable", "项目存储无法读取") from exc

    def _parse_raw(self, raw: bytes) -> StoreSnapshot:
        try:
            data: StoreSnapshot = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProjectStoreError("store_unavailable", "项目存储无法读取") from exc
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("projects"), list):
            raise ProjectStoreError("store_schema_invalid", "项目存储版本或格式无效")
        if isinstance(data.get("revision"), bool) or not isinstance(data.get("revision"), int) or int(data["revision"]) < 1:
            raise ProjectStoreError("store_schema_invalid", "项目存储 revision 无效")
        for project in data["projects"]:
            if not isinstance(project, dict):
                raise ProjectStoreError("store_schema_invalid", "项目存储格式无效")
            _normalize_project(project)
        self.boot_error = None
        return data

    def _load(self) -> StoreSnapshot:
        return self._parse_raw(self._read_raw())

    def _read(self) -> StoreSnapshot:
        raw = self._read_raw()
        snapshot = self._snapshot
        if snapshot is not None and snapshot[0] == raw:
            self.boot_error = None
            return snapshot[1]
        data = self._parse_raw(raw)
        self._snapshot = (raw, data)
        return data

    def _save(self, data: StoreSnapshot, *, expected_store_revision: int, expected_raw: bytes | None = None) -> None:
        if expected_raw is None or self._read_raw() != expected_raw:
            current = self._load()
            if int(current["revision"]) != expected_store_revision:
                raise ProjectStoreError("revision_conflict", "项目存储已被更新，请重试")
        data["revision"] = expected_store_revision + 1
        _atomic(self.path, data)

    @staticmethod
    def _find(data: StoreSnapshot, project_id: str, *, include_deleted: bool = False) -> Project:
        if not SAFE_ID.fullmatch(project_id): raise ProjectStoreError("project_id_invalid", "项目 ID 无效")
        for project in data["projects"]:
            if project.get("id") == project_id and (include_deleted or not project.get("deletion")): return project
        raise ProjectStoreError("project_not_found", "项目不存在")
    @staticmethod
    def _revision(project: Project, expected: int | None) -> None:
        if expected is None:
            return
        if isinstance(expected, bool) or not isinstance(expected, int):
            raise ProjectStoreError("revision_invalid", "expected revision 必须是整数")
        if expected != int(project.get("revision", 0)):
            raise ProjectStoreError("revision_conflict", "项目已被更新，请刷新后重试")
    @staticmethod
    def _touch(project: Project, actor: str, action: str, detail: AuditDetail) -> None:
        project["revision"] = int(project.get("revision", 0)) + 1; project["updated_at"] = _now()
        project.setdefault("audit", []).append({"id": "audit-" + secrets.token_hex(8), "at": project["updated_at"], "actor": actor, "action": action, "detail": copy.deepcopy(detail)})

    @staticmethod
    def _invalidate(project: Project, document: str) -> None:
        identity = _document_identity(project["documents"][document])
        source: JsonRecord = {
            "document": document,
            "document_version": identity["document_version"],
            "consumer_surface_digest": identity["consumer_surface_digest"],
            "invalidated_at": _now(),
        }
        for target in DOWNSTREAM[document]:
            consumer = project["delivery"] if target == "delivery" else project["documents"][target]
            existing = [item for item in consumer.setdefault("stale_sources", []) if item.get("document") != document]
            consumer["stale_sources"] = existing + [copy.deepcopy(source)]
            labels = [DOCUMENT_LABELS.get(str(item.get("document")), str(item.get("document"))) for item in consumer["stale_sources"]]
            consumer.update({"stale": True, "stale_reason": "、".join(labels) + " 已更新"})
            if target == "delivery" and consumer.get("state") != "not_started":
                consumer["state"] = "stale"

    @staticmethod
    def _consume_stale_inputs(project: Project, document_name: str, consumed_upstream: dict[str, DocumentIdentity] | None) -> None:
        document = project["documents"][document_name]
        stale_sources = document.setdefault("stale_sources", [])
        if not stale_sources:
            if consumed_upstream:
                raise ProjectStoreError("stale_provenance_unexpected", "当前文档没有待确认的上游输入")
            return
        if consumed_upstream is None:
            return
        if not isinstance(consumed_upstream, dict):
            raise ProjectStoreError("stale_provenance_invalid", "上游消费依据必须是对象")
        required = {str(item.get("document")): item for item in stale_sources}
        if set(consumed_upstream) != set(required):
            raise ProjectStoreError("stale_provenance_incomplete", "上游消费依据必须覆盖全部过期来源")
        consumed_at = _now()
        normalized: dict[str, DocumentIdentity] = {}
        for source_name, stale_source in required.items():
            supplied = consumed_upstream[source_name]
            if not isinstance(supplied, dict):
                raise ProjectStoreError("stale_provenance_invalid", "上游消费依据格式无效")
            current_source = project["documents"].get(source_name)
            if current_source is None:
                raise ProjectStoreError("stale_provenance_invalid", "上游文档不存在")
            current = _document_identity(current_source)
            expected = {
                "document_version": stale_source.get("document_version"),
                "consumer_surface_digest": stale_source.get("consumer_surface_digest"),
            }
            actual: JsonRecord = {
                "document_version": supplied.get("document_version"),
                "consumer_surface_digest": supplied.get("consumer_surface_digest"),
            }
            if isinstance(actual["document_version"], bool) or not isinstance(actual["document_version"], int) or not _is_digest(actual["consumer_surface_digest"]):
                raise ProjectStoreError("stale_provenance_invalid", "上游文档版本或消费面摘要格式无效")
            if expected != current or actual != current:
                raise ProjectStoreError("stale_provenance_mismatch", "上游文档版本或消费面摘要不匹配")
            normalized[source_name] = {**current, "consumed_at": consumed_at}
        document["consumed_inputs"] = normalized
        document.update({"stale": False, "stale_reason": "", "stale_sources": []})
    def list_projects(self) -> list[Project]: return [_public(p) for p in sorted([p for p in self._read()["projects"] if not p.get("deletion")], key=lambda x: x.get("updated_at", ""), reverse=True)]
    def get_project(self, project_id: str) -> Project: return _public(self._find(self._read(), project_id))
    def deletion_preview(self, project_ids):
        return WorkTrash(self).preview(project_ids)

    def delete_projects(self, project_ids, *, expected_revisions, move_folders=False, folder_project_ids=None):
        return WorkTrash(self).delete(project_ids, expected_revisions=expected_revisions,
                                      move_folders=move_folders, folder_project_ids=folder_project_ids)

    def deleted_projects(self):
        return WorkTrash(self).deleted()

    def restore_projects(self, project_ids, *, expected_revisions, batch_id=None):
        return WorkTrash(self).restore(project_ids, expected_revisions=expected_revisions, batch_id=batch_id)

    def dismiss_deleted_project(self, project_id, *, expected_revision):
        return WorkTrash(self).dismiss(project_id, expected_revision=expected_revision)

    def create_project(self, *, title: str, platform: str = "未指定", local_workspace: str | None = None, account: str = "") -> Project:
        title = str(title or "").strip()
        if not title: raise ProjectStoreError("title_required", "项目名称不能为空")
        if len(title) > 120: raise ProjectStoreError("title_too_long", "项目名称不能超过 120 个字符")
        local_path = ""; label = "尚未连接本地素材"
        if local_workspace:
            path = Path(local_workspace).expanduser().resolve()
            if not path.is_dir(): raise ProjectStoreError("workspace_not_found", "本地素材目录不存在")
            local_path, label = str(path), workspace_label(path)
        now = _now(); project: Project = {"schema_version": PROJECT_SCHEMA_VERSION, "id": f"{_slug(title)}-{secrets.token_hex(5)}", "title": title, "platform": str(platform or "未指定")[:40], "account": str(account or "")[:80], "status": "planning", "revision": 1, "created_at": now, "updated_at": now, "local_workspace": {"workspace_id": "workspace-" + secrets.token_hex(8), "label": label, "local_path": local_path, "path_digest": _digest(local_path) if local_path else None}, "references": [], "assets": [], "inbox_confirmations": [], "documents": {n: _document(n) for n in DOCUMENT_NAMES}, "delivery": {"state": "not_started", "stale": False, "stale_reason": "", "stale_sources": [], "consumed_inputs": {}, "artifacts": []}, "publishing": {"state": "not_published", "published_at": None, "links": [], "metrics": {}}, "publishing_history": [], "analysis": {"state": "not_started", "tier": "metadata", "transcript_state": "not_started", "preview_state": "not_started"}, "audit": [{"id": "audit-" + secrets.token_hex(8), "at": now, "actor": "user", "action": "project_created", "detail": {"platform": str(platform or "未指定")[:40]}}]}
        if local_workspace:
            project["local_workspace"]["connection_path"] = str(Path(local_workspace).expanduser().absolute())
        with self._transaction() as data:
            data["projects"].append(project)
        return _public(project)

    def update_project(self, project_id: str, changes: dict[str, str], *, expected_revision: int | None = None, actor: str = "user") -> Project:
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision); applied = {}
            for key, value in changes.items():
                if key not in {"title", "platform", "account", "status"}: raise ProjectStoreError("field_not_editable", f"字段不可编辑：{key}")
                text = str(value or "").strip()
                if key == "title" and not text: raise ProjectStoreError("title_required", "项目名称不能为空")
                applied[key] = text[:120 if key == "title" else 80]; project[cast("EditableField", key)] = applied[key]
            self._touch(project, actor, "project_updated", applied)
        return _public(project)

    def connect_workspace(self, project_id: str, local_workspace: str, *, expected_revision: int | None = None, actor: str = "user") -> Project:
        path = Path(local_workspace).expanduser().resolve()
        if not path.is_dir(): raise ProjectStoreError("workspace_not_found", "本地素材目录不存在")
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision)
            project["local_workspace"] = {"workspace_id": project.get("local_workspace", {}).get("workspace_id") or "workspace-" + secrets.token_hex(8), "label": workspace_label(path), "local_path": str(path), "path_digest": _digest(str(path))}; project["analysis"]["state"] = "not_started"
            project["local_workspace"]["connection_path"] = str(Path(local_workspace).expanduser().absolute())
            self._touch(project, actor, "workspace_connected", {"label": path.name})
        return _public(project)
    def local_workspace_path(self, project_id: str) -> Path:
        project = self._find(self._read(), project_id); value = str((project.get("local_workspace") or {}).get("local_path") or "")
        path = Path(value).expanduser().resolve() if value else None
        if path is None: raise ProjectStoreError("workspace_not_connected", "尚未连接本地素材目录")
        if not path.is_dir(): raise ProjectStoreError("workspace_not_found", "已连接的本地素材目录不可用")
        return path
    def patch_document(self, project_id: str, document_name: str, replacements: dict[str, str], *, selected_block_ids: list[str], consumed_upstream: dict[str, DocumentIdentity] | None = None, expected_revision: int | None = None, actor: str = "user", reason: str = "manual_patch") -> Project:
        if document_name not in DOCUMENT_NAMES: raise ProjectStoreError("document_invalid", "文档类型无效")
        if not isinstance(selected_block_ids, list) or not selected_block_ids or any(not isinstance(value, str) or not value for value in selected_block_ids) or len(set(selected_block_ids)) != len(selected_block_ids): raise ProjectStoreError("selection_invalid", "必须选择至少一个且不重复的区块")
        if not isinstance(replacements, dict): raise ProjectStoreError("patch_contract_invalid", "替换内容必须是对象")
        if set(replacements) != set(selected_block_ids): raise ProjectStoreError("patch_contract_invalid", "替换内容必须与选中区块完全一致")
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision); doc = project["documents"][document_name]; by_id = {b["id"]: b for b in doc["blocks"]}
            unknown = [i for i in selected_block_ids if i not in by_id]
            if unknown: raise ProjectStoreError("block_not_found", "区块不存在：" + "、".join(unknown))
            locked = [i for i in selected_block_ids if by_id[i].get("locked")]
            if locked: raise ProjectStoreError("block_locked", "区块已锁定：" + "、".join(locked))
            self._consume_stale_inputs(project, document_name, consumed_upstream)
            for block_id in selected_block_ids:
                body = str(replacements[block_id]).strip()
                if len(body) > 50_000: raise ProjectStoreError("block_too_large", "单个区块不能超过 50,000 字符")
                by_id[block_id]["body"] = body
            doc["version"] += 1
            doc["state"] = "draft"
            doc["history"].append(_history(doc["version"], doc["blocks"], reason, actor))
            _refresh_authority_bridge(document_name, doc)
            self._invalidate(project, document_name)
            self._touch(project, actor, "document_patched", {"document": document_name, "blocks": selected_block_ids, "version": doc["version"], "reason": reason})
        return _public(project)

    def save_blocks(self, project_id: str, document_name: str, blocks: list[DocumentBlock], *, base_version: int, consumed_upstream: dict[str, DocumentIdentity] | None = None, expected_revision: int | None = None, actor: str = "user", reason: str = "save_blocks") -> Project:
        if document_name not in DOCUMENT_NAMES: raise ProjectStoreError("document_invalid", "文档类型无效")
        if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1: raise ProjectStoreError("version_invalid", "base_version 必须是正整数")
        if not isinstance(blocks, list): raise ProjectStoreError("blocks_invalid", "区块列表必须是数组")
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision); doc = project["documents"][document_name]
            if int(doc["version"]) != base_version: raise ProjectStoreError("version_conflict", "文档版本已变化，请重新读取后重试")
            old_by_id = {b["id"]: b for b in doc["blocks"]}
            normalized: list[DocumentBlock] = []
            seen_ids: set[str] = set()
            for raw in blocks:
                if not isinstance(raw, dict): raise ProjectStoreError("blocks_invalid", "区块格式无效")
                block_id = raw.get("id")
                if not isinstance(block_id, str) or not block_id or block_id in seen_ids: raise ProjectStoreError("blocks_invalid", "区块编号无效或重复")
                seen_ids.add(block_id)
                body = str(raw.get("body") if raw.get("body") is not None else "").strip()
                if len(body) > 50_000: raise ProjectStoreError("block_too_large", "单个区块不能超过 50,000 字符")
                old = old_by_id.get(block_id)
                title = str(raw["title"]) if "title" in raw and raw["title"] is not None else (str(old.get("title") or "") if old is not None else "")
                if old is not None and old.get("locked"):
                    if body != str(old.get("body") or "").strip(): raise ProjectStoreError("block_locked", "区块已锁定：" + block_id)
                    locked = True
                else:
                    locked = bool(raw.get("locked", False)) if old is None else bool(raw.get("locked", old.get("locked", False)))
                entry: DocumentBlock = {"id": block_id, "title": title, "body": body, "locked": locked}
                if "link" in raw:
                    if raw["link"] is not None:
                        if not isinstance(raw["link"], dict):
                            raise ProjectStoreError("blocks_invalid", "区块关联信息必须是对象")
                        entry["link"] = copy.deepcopy(raw["link"])
                elif old is not None and "link" in old:
                    entry["link"] = copy.deepcopy(old["link"])
                normalized.append(entry)
            missing_locked = [b["id"] for b in doc["blocks"] if b.get("locked") and b["id"] not in seen_ids]
            if missing_locked: raise ProjectStoreError("block_locked", "区块已锁定：" + "、".join(missing_locked))
            self._consume_stale_inputs(project, document_name, consumed_upstream)
            doc["blocks"] = normalized
            doc["version"] += 1
            doc["state"] = "draft"
            doc["history"].append(_history(doc["version"], doc["blocks"], reason, actor))
            _refresh_authority_bridge(document_name, doc)
            self._invalidate(project, document_name)
            self._touch(project, actor, "document_patched", {"document": document_name, "blocks": [b["id"] for b in normalized], "version": doc["version"], "reason": reason})
        return _public(project)

    def set_block_lock(self, project_id: str, document_name: str, block_id: str, locked: bool, *, expected_revision: int | None = None, actor: str = "user") -> Project:
        if document_name not in DOCUMENT_NAMES: raise ProjectStoreError("document_invalid", "文档类型无效")
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision)
            try: block = next(b for b in project["documents"][document_name]["blocks"] if b["id"] == block_id)
            except StopIteration: raise ProjectStoreError("block_not_found", "区块不存在")
            block["locked"] = bool(locked); self._touch(project, actor, "block_locked" if locked else "block_unlocked", {"document": document_name, "block_id": block_id})
        return _public(project)
    def document_diff(self, project_id: str, document_name: str, from_version: int, to_version: int) -> str:
        project = self._find(self._read(), project_id); doc = project["documents"].get(document_name)
        if doc is None: raise ProjectStoreError("document_invalid", "文档类型无效")
        versions = {int(v["version"]): v for v in doc["history"]}
        if from_version not in versions or to_version not in versions: raise ProjectStoreError("version_not_found", "版本不存在")
        return "".join(difflib.unified_diff(_text(versions[from_version]["blocks"]).splitlines(True), _text(versions[to_version]["blocks"]).splitlines(True), fromfile=f"{document_name}@v{from_version}", tofile=f"{document_name}@v{to_version}"))
    def rollback_document(self, project_id: str, document_name: str, target_version: int, *, consumed_upstream: dict[str, DocumentIdentity] | None = None, expected_revision: int | None = None, actor: str = "user") -> Project:
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision); doc = project["documents"].get(document_name)
            if doc is None: raise ProjectStoreError("document_invalid", "文档类型无效")
            target = next((v for v in doc["history"] if int(v["version"]) == int(target_version)), None)
            if target is None: raise ProjectStoreError("version_not_found", "回滚目标版本不存在")
            self._consume_stale_inputs(project, document_name, consumed_upstream)
            current_blocks = doc["blocks"]
            current_locked = {b["id"]: b for b in current_blocks if b.get("locked")}
            restored: list[DocumentBlock] = []
            restored_ids: set[str] = set()
            for raw in target["blocks"]:
                bid = raw["id"]
                restored_ids.add(bid)
                if bid in current_locked:
                    restored.append(copy.deepcopy(current_locked[bid]))
                else:
                    entry = copy.deepcopy(raw)
                    entry["locked"] = False
                    restored.append(entry)
            for idx, block in enumerate(current_blocks):
                if block.get("locked") and block["id"] not in restored_ids:
                    restored.insert(min(idx, len(restored)), copy.deepcopy(block))
            doc["blocks"] = restored; doc["version"] += 1; doc["state"] = "draft"; doc["history"].append(_history(doc["version"], doc["blocks"], f"rollback_from_v{target_version}", actor)); _refresh_authority_bridge(document_name, doc); self._invalidate(project, document_name)
            self._touch(project, actor, "document_rolled_back", {"document": document_name, "target_version": target_version, "new_version": doc["version"]})
        return _public(project)

    def add_reference(self, project_id: str, *, title: str, url: str, platform: str, note: str = "", expected_revision: int | None = None) -> Project:
        title, url = str(title or "").strip(), str(url or "").strip()
        if not title or not url or not url.startswith(("https://", "http://")): raise ProjectStoreError("reference_invalid", "参考素材需要标题和有效链接")
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision); project["references"].append({"id": "reference-" + secrets.token_hex(8), "asset_role": REFERENCE_ASSET_ROLE, "editing_eligible": False, "title": title[:160], "url": url[:2000], "platform": str(platform or "未指定")[:40], "note": str(note or "")[:2000], "created_at": _now()})
            self._touch(project, "user", "reference_added", {"title": title[:160]})
        return _public(project)

    def confirm_inbox_batch(
        self,
        project_id: str,
        *,
        plan_digest: str,
        batch_id: str,
        target_project_id: str,
        expected_revision: int,
        media_ids: list[str],
        actor: str = "user",
    ) -> tuple[Project, InboxConfirmation]:
        if not _is_digest(plan_digest):
            raise ProjectStoreError("plan_digest_invalid", "分批计划摘要无效")
        if not SAFE_ID.fullmatch(batch_id) or not isinstance(media_ids, list) or not media_ids:
            raise ProjectStoreError("batch_invalid", "分批内容无效")
        if any(not isinstance(value, str) or not value for value in media_ids):
            raise ProjectStoreError("batch_invalid", "分批内容无效")
        with self._transaction() as data:
            project = self._find(data, project_id)
            target = self._find(data, target_project_id)
            if project["id"] != target["id"]:
                raise ProjectStoreError("target_project_invalid", "当前版本只能确认到当前项目")
            self._revision(project, expected_revision)
            existing = next(
                (
                    item
                    for item in project["inbox_confirmations"]
                    if item.get("plan_digest") == plan_digest and item.get("batch_id") == batch_id
                ),
                None,
            )
            if existing is not None:
                return _public(project), copy.deepcopy(existing)
            confirmation: InboxConfirmation = {
                "confirmation_id": "batch-confirmation-" + secrets.token_hex(8),
                "status": "confirmed",
                "plan_digest": plan_digest,
                "batch_id": batch_id,
                "target_project_id": target_project_id,
                "media_ids": list(media_ids),
                "confirmed_at": _now(),
            }
            project["inbox_confirmations"].append(confirmation)
            self._touch(
                project,
                actor,
                "inbox_batch_confirmed",
                {"plan_digest": plan_digest, "batch_id": batch_id, "media_count": len(media_ids)},
            )
        return _public(project), copy.deepcopy(confirmation)

    def add_asset_reference(
        self,
        project_id: str,
        *,
        asset: Mapping[str, str | int | None],
        intended_use: str,
        expected_revision: int,
        actor: str = "user",
    ) -> Project:
        asset_id = str(asset.get("asset_id") or "")
        intended_use = str(intended_use or "").strip()
        if not asset_id or not intended_use or len(intended_use) > 80:
            raise ProjectStoreError("asset_reference_invalid", "素材引用参数无效")
        with self._transaction() as data:
            project = self._find(data, project_id)
            self._revision(project, expected_revision)
            if any(item.get("asset_id") == asset_id for item in project["assets"]):
                raise ProjectStoreError("asset_reference_exists", "该素材已加入项目")
            reference: JsonRecord = {
                "asset_id": asset_id,
                "title": str(asset.get("title") or "")[:160],
                "category": str(asset.get("category") or "")[:80],
                "intended_use": intended_use,
                "source_sha256": str(asset.get("source_sha256") or ""),
                "added_at": _now(),
            }
            project["assets"].append(reference)
            self._touch(project, actor, "project_asset_added", {"asset_id": asset_id, "intended_use": intended_use})
        return _public(project)

    def reject_known_reference_ids(self, project_id: str, asset_ids: list[str]) -> list[str]:
        if not isinstance(asset_ids, list) or any(not isinstance(value, str) or not value for value in asset_ids) or len(set(asset_ids)) != len(asset_ids):
            raise ProjectStoreError("asset_ids_invalid", "资产 ID 必须是不重复的非空字符串")
        project = self._find(self._read(), project_id)
        reference_ids = {str(item.get("id")) for item in project.get("references", [])}
        rejected = [asset_id for asset_id in asset_ids if asset_id in reference_ids]
        if rejected:
            raise ProjectStoreError("reference_asset_forbidden", "reference 资产不能进入可剪候选：" + "、".join(rejected))
        return list(asset_ids)

    def record_document_bridge_export(self, project_id: str, document_name: str, *, source_document_version: int, source_consumer_surface_digest: str, target_content_digest: str, expected_revision: int | None = None, actor: str = "system") -> Project:
        if document_name not in AUTHORITY_BRIDGE_TARGETS:
            raise ProjectStoreError("bridge_document_invalid", "只有 Brief 和脚本需要项目包输入桥接")
        if isinstance(source_document_version, bool) or not isinstance(source_document_version, int) or not _is_digest(source_consumer_surface_digest):
            raise ProjectStoreError("bridge_source_invalid", "桥接源版本或消费面摘要格式无效")
        if not _is_digest(target_content_digest):
            raise ProjectStoreError("bridge_target_digest_invalid", "桥接目标内容摘要无效")
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision)
            document = project["documents"][document_name]
            current = _document_identity(document)
            supplied = {"document_version": source_document_version, "consumer_surface_digest": source_consumer_surface_digest}
            if supplied != current:
                raise ProjectStoreError("bridge_source_conflict", "Brief/脚本桥接源版本或消费面摘要已过期")
            bridge = document["authority_bridge"]
            bridge.update(
                exported_source_document_version=current["document_version"],
                exported_source_consumer_surface_digest=current["consumer_surface_digest"],
                target_content_digest=target_content_digest,
                exported_at=_now(),
                export_state="current",
            )
            self._touch(project, actor, "document_bridge_exported", {"document": document_name, "document_version": current["document_version"], "source_consumer_surface_digest": current["consumer_surface_digest"], "target_content_digest": target_content_digest})
        return _public(project)

    @staticmethod
    def _publishing_payload(value: PublicationInput) -> Publication:
        allowed = {"publishedAt", "links", "metrics", "reviewConclusion", "nextConstraint"}
        unknown = set(value) - allowed
        if unknown:
            raise ProjectStoreError("publishing_field_invalid", "发布记录包含不可编辑字段")

        published_at = str(value.get("publishedAt") or "").strip()
        if published_at:
            try:
                parsed_at = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ProjectStoreError("published_at_invalid", "发布时间格式无效") from exc
            if parsed_at.tzinfo is None:
                raise ProjectStoreError("published_at_invalid", "发布时间必须包含时区")
            published_at = parsed_at.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        raw_links = value.get("links", [])
        if not isinstance(raw_links, list) or len(raw_links) > MAX_PUBLIC_LINKS:
            raise ProjectStoreError("publishing_links_invalid", "公开链接数量无效")
        links: list[str] = []
        for raw_link in raw_links:
            link = str(raw_link or "").strip()
            parsed_link = urllib.parse.urlsplit(link)
            if parsed_link.scheme not in {"https", "http"} or not parsed_link.hostname or parsed_link.username or parsed_link.password or len(link) > 2_000:
                raise ProjectStoreError("publishing_link_invalid", "发布链接必须是有效公开链接")
            if link not in links:
                links.append(link)

        raw_metrics = value.get("metrics", {})
        if not isinstance(raw_metrics, dict) or set(raw_metrics) - set(PUBLISHING_METRICS):
            raise ProjectStoreError("publishing_metrics_invalid", "指标字段无效")
        metrics: dict[str, int] = {}
        for name, raw_metric in raw_metrics.items():
            if isinstance(raw_metric, bool):
                raise ProjectStoreError("publishing_metric_invalid", "指标必须是非负整数")
            try:
                metric = int(raw_metric)
            except (TypeError, ValueError) as exc:
                raise ProjectStoreError("publishing_metric_invalid", "指标必须是非负整数") from exc
            if metric < 0 or metric > 2_000_000_000:
                raise ProjectStoreError("publishing_metric_invalid", "指标超出允许范围")
            metrics[name] = metric

        review_conclusion = str(value.get("reviewConclusion") or "").strip()
        next_constraint = str(value.get("nextConstraint") or "").strip()
        if len(review_conclusion) > 4_000 or len(next_constraint) > 2_000:
            raise ProjectStoreError("publishing_review_too_long", "复盘内容超出长度限制")
        if LOCAL_ABSOLUTE_PATH.search(review_conclusion) or LOCAL_ABSOLUTE_PATH.search(next_constraint):
            raise ProjectStoreError("publishing_review_private", "复盘内容不能包含本地绝对路径")
        if not (published_at or links or metrics or review_conclusion or next_constraint):
            raise ProjectStoreError("publishing_empty", "请至少填写一项发布或复盘信息")
        return {
            "state": "published" if (published_at or links) else "reviewed",
            "published_at": published_at or None,
            "links": links,
            "metrics": metrics,
            "review_conclusion": review_conclusion,
            "next_constraint": next_constraint,
            "reviewed_at": _now(),
        }

    def record_publishing(self, project_id: str, value: PublicationInput, *, expected_revision: int | None = None, actor: str = "user") -> Project:
        if not isinstance(value, dict):
            raise ProjectStoreError("publishing_invalid", "发布记录必须是对象")
        publishing = self._publishing_payload(value)
        with self._transaction() as data:
            project = self._find(data, project_id); self._revision(project, expected_revision)
            history = project.setdefault("publishing_history", [])
            snapshot_core: PublicationSnapshot = {
                **copy.deepcopy(publishing),
                "snapshot_version": len(history) + 1,
                "project_revision": int(project["revision"]) + 1,
                "account": str(project.get("account") or "").strip(),
                "platform": str(project.get("platform") or "").strip(),
            }
            canonical = json.dumps(snapshot_core, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            snapshot: PublicationSnapshot = {
                **snapshot_core,
                "snapshot_id": "publishing-" + secrets.token_hex(8),
                "snapshot_digest": _digest(canonical),
            }
            history.append(copy.deepcopy(snapshot))
            project["publishing"] = {
                **copy.deepcopy(publishing),
                "snapshot_id": snapshot["snapshot_id"],
                "snapshot_version": snapshot["snapshot_version"],
                "snapshot_digest": snapshot["snapshot_digest"],
            }
            audit_detail: AuditDetail = {
                "snapshot_id": snapshot["snapshot_id"],
                "snapshot_version": snapshot["snapshot_version"],
                "snapshot_digest": snapshot["snapshot_digest"],
                "has_published_at": bool(publishing["published_at"]),
                "link_count": len(publishing["links"]),
                "metric_fields": sorted(publishing["metrics"]),
                "has_review_conclusion": bool(publishing["review_conclusion"]),
                "has_next_constraint": bool(publishing["next_constraint"]),
            }
            self._touch(project, actor, "publishing_recorded", audit_detail)
        return _public(project)

    def account_review_context(self, project_id: str) -> list[dict[str, str]]:
        data = self._read(); current = self._find(data, project_id)
        account = str(current.get("account") or "").strip()
        platform = str(current.get("platform") or "").strip()
        if not account:
            return []
        context: list[dict[str, str]] = []
        for project in data["projects"]:
            if project.get("deletion") or project.get("id") == current["id"]:
                continue
            snapshots: Sequence[PublicationSnapshot | LegacyReview] = project.get("publishing_history") or []
            if not snapshots:
                legacy = project.get("publishing") or {}
                review: LegacyReview = {
                    **legacy,
                    "account": str(project.get("account") or "").strip(),
                    "platform": str(project.get("platform") or "").strip(),
                    "snapshot_id": "",
                    "snapshot_digest": "",
                }
                snapshots = [review]
            for snapshot in snapshots:
                if str(snapshot.get("account") or "").strip() != account or str(snapshot.get("platform") or "").strip() != platform:
                    continue
                conclusion = str(snapshot.get("review_conclusion") or "").strip()
                constraint = str(snapshot.get("next_constraint") or "").strip()
                if conclusion or constraint:
                    context.append({
                        "review_conclusion": conclusion,
                        "next_constraint": constraint,
                        "snapshot_id": str(snapshot.get("snapshot_id") or ""),
                        "snapshot_digest": str(snapshot.get("snapshot_digest") or ""),
                        "project_id": str(project.get("id") or ""),
                        "recorded_at": str(snapshot.get("reviewed_at") or ""),
                    })
        context.sort(key=lambda item: (item["recorded_at"], item["snapshot_id"]), reverse=True)
        return context[:12]
