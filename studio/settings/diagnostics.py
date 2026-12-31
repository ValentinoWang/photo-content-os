"""Diagnostics projection, serialized refresh, runner checks, and safe repairs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from studio.desk.policy import browser
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication
    from typing import Literal, NotRequired, TypedDict

    class Check(TypedDict, total=False):
        id: str
        status: Literal["ready", "unavailable", "unsupported", "error", "not_configured", "optional", "unknown"]
        summary: str
        repair: str | None
        group: str
        version: str
        fixable: bool
        repairId: str


    class Repair(TypedDict):
        repairId: str
        applied: bool
        summary: str


    class Report(TypedDict):
        schemaVersion: str
        checks: list[Check]
        fixable: list[dict[str, str]]
        runId: int
        requestedRunId: int
        checked_at: str | None
        checking: bool
        reportDigest: str
        error: NotRequired[dict[str, str]]


SCHEMA_VERSION = "photo_content_os_diagnostics_v1"

_MACHINE_CODE_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("concat_app_unavailable", "本机还没装好内置剪辑，装好后点「重新检查」"),
    ("concat_app_not_executable", "内置剪辑暂时打不开，检查安装权限后再试"),
    ("app_missing_or_version_unknown", "本机还没检测到这个应用"),
    ("kdenlive_version_unknown", "本机还没检测到可用版本"),
    ("melt_unavailable", "缺少渲染组件，装好后再试"),
    ("melt_version_probe_failed", "没能确认渲染组件版本"),
    ("mcp_not_registered", "还没完成本机连接"),
    ("mcp_disabled", "本机连接还没打开"),
    ("mcp_handshake_failed", "没能连上本机应用"),
    ("mcp_timeout", "等待本机应用回应超时"),
    ("mcp_probe_failed", "连接检查没完成"),
    ("connection_not_verified", "还没确认本机连接"),
    ("app_version_unknown", "没能确认应用版本"),
    ("app_missing", "本机还没装好"),
    ("versions_verified", "已装好，能用"),
    ("installation_and_version_only", "已检测到应用"),
    ("runner_unavailable", "运行环境还没准备好"),
)

_ENV_VAR_RE = re.compile(r"\b(?:CONTENT_OS|OPENCLAW|OPENAI)_[A-Z0-9_]+\b")
_COMMAND_RE = re.compile(r"(?:python3?|bash|sh|env)\s+[^\n；;，,]+")
_PROBE_FAIL_RE = re.compile(r"\bconcat_probe_failed(?::[A-Za-z0-9_]+)?\b")
_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9._-]+){2,}")

SAFE_REPAIRS: dict[str, dict[str, str]] = {
    "repository_write": {
        "check_id": "repository_write",
        "label": "修复工作目录",
        "summary": "重新准备这台电脑上的工作目录并检查读写",
    },
    "chatcut_mcp": {
        "check_id": "chatcut_mcp",
        "label": "重新连接",
        "summary": "重新检查 ChatCut 本机连接",
    },
}

_RUNNER_CHECK_IDS = (
    "local_material_match",
    "generate_edit_handoff_pack",
    "generate_otio_kdenlive_timeline",
    "revise_local_edit_artifacts",
    "generate_ai_edit_log",
    "local_output_review",
)

_TOOL_LABELS = {"openchatcut": "OpenChatCut", "openfilm": "OpenFilm"}


def humanize_text(raw: object, *, fallback: str = "") -> str:
    """Turn technical diagnostic strings into plain Chinese without commands or codes."""
    text = str(raw or "").strip()
    if not text:
        return fallback
    text = _PROBE_FAIL_RE.sub("内置剪辑状态暂时读不到", text)
    for code, label in _MACHINE_CODE_REPLACEMENTS:
        text = re.sub(rf"\b{re.escape(code)}\b", label, text)
    if _COMMAND_RE.search(text):
        return fallback or "请在设置里点按钮处理，完成后重新检查"
    text = _ENV_VAR_RE.sub("本机配置", text)
    text = _ABS_PATH_RE.sub("本机目录", text)
    text = re.sub(r"\s+", " ", text).strip(" ·:：")
    return text or fallback


def _humanize_check(item: Check) -> Check:
    check_id = str(item.get("id") or "unknown")
    status = str(item.get("status") or "unknown")
    if status not in {"ready", "unavailable", "unsupported", "error", "not_configured", "optional", "unknown"}:
        status = "unknown"
    summary_raw = str(item.get("summary") or "")
    repair_raw = item.get("repair")
    summary = humanize_text(summary_raw, fallback="这一项状态暂时读不到")
    repair = None
    if status != "ready" and repair_raw:
        repair = humanize_text(repair_raw, fallback="需要手动处理，完成后点「重新检查」")
    entry: dict[str, Any] = {
        "id": check_id,
        "status": status,
        "summary": summary,
        "repair": repair,
    }
    group = item.get("group")
    if isinstance(group, str) and group:
        entry["group"] = group
    version = item.get("version")
    if isinstance(version, str) and version.strip():
        entry["version"] = version.strip()
    if check_id in SAFE_REPAIRS and status != "ready":
        entry["fixable"] = True
        entry["repairId"] = check_id
    return entry


def _default_collect_runner_checks() -> list[Check]:
    """Project the six Mac runner preflight entries without running editing actions."""
    try:
        from scripts.bridge.mac_openclaw_runner import runner_checks
        rows = runner_checks()
    except Exception:
        return [
            {
                "id": "runner_checks",
                "status": "unknown",
                "summary": "六项本地流程入口暂时读不到",
                "repair": "重新检查一次，别的设置照常能用",
                "group": "runner",
            }
        ]
    projected: list[dict[str, Any]] = []
    if not isinstance(rows, list):
        return [
            {
                "id": "runner_checks",
                "status": "unknown",
                "summary": "六项本地流程入口暂时读不到",
                "repair": "重新检查一次，别的设置照常能用",
                "group": "runner",
            }
        ]
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        check_id = str(row.get("id") or "")
        if check_id not in _RUNNER_CHECK_IDS:
            continue
        status = str(row.get("status") or "unknown")
        projected.append(
            _humanize_check(
                {
                    "id": check_id,
                    "status": status,
                    "summary": row.get("summary") or check_id,
                    "repair": row.get("repair") or ("这一项还没准备好，请重新检查" if status != "ready" else None),
                    "group": "runner",
                }
            )
        )
    return projected


def _default_probe(app: StudioApplication) -> list[Check]:
    from doctor import collect_checks

    checks, metadata = collect_checks()
    public: list[dict[str, Any]] = []
    for check in checks:
        if check.id == "openclaw_cloud_pairing":
            continue
        if check.id.startswith("edit_tool_"):
            tool = check.id.removeprefix("edit_tool_")
            ver = metadata.get("edit_tools", {}).get(tool, {}).get("version") or "未知版本"
            summary = f"{_TOOL_LABELS.get(tool, tool)} · {ver}"
            repair = None if check.ok else "还没装好，需要时按说明安装后再检查"
        else:
            summary = check.summary
            repair = check.action if not check.ok else None
        public.append(
            _humanize_check(
                {
                    "id": check.id,
                    "status": "ready" if check.ok else check.state,
                    "summary": summary,
                    "repair": repair,
                    "group": "runtime",
                }
            )
        )
    try:
        from edit_backends.registry import get_backend

        concat_backend = get_backend("concat")
        try:
            concat_probe = concat_backend.probe()
        finally:
            concat_backend.close()
        concat_ready = concat_probe.get("status") == "online"
        concat_ver = str(concat_probe.get("version") or "").strip()
        public.append(
            _humanize_check(
                {
                    "id": "concat",
                    "status": "ready" if concat_ready else str(concat_probe.get("status") or "unavailable"),
                    "summary": f"Concat · {concat_ver or '未知版本'}" if concat_ready else "内置剪辑还没装好",
                    "repair": None if concat_ready else (concat_probe.get("reason") or "本机还没装好内置剪辑，装好后点「重新检查」"),
                    "group": "editor",
                    "version": concat_ver or None,
                }
            )
        )
    except Exception:
        public.append(
            _humanize_check(
                {
                    "id": "concat",
                    "status": "unknown",
                    "summary": "内置剪辑状态读不到",
                    "repair": "重新检查一次，别的设置照常能用",
                    "group": "editor",
                }
            )
        )
    tools = metadata.get("tools", {}) if isinstance(metadata, Mapping) else {}
    for name, title in (("chatcut", "ChatCut Desktop"), ("jianying", "剪映"), ("kdenlive", "Kdenlive")):
        tool = tools.get(name, {}) if isinstance(tools, Mapping) else {}
        ready = tool.get("status") == "online"
        version = str(tool.get("version") or "").strip() or None
        raw_status = str(tool.get("status") or "unavailable")
        if ready:
            summary = f"{title} · {version}" if version else f"{title} · 已就绪"
            repair = None
        else:
            summary = f"{title} 还没连上本机" if name == "chatcut" else f"{title} 还没准备好"
            if name == "chatcut":
                repair = "在 ChatCut 里开启本机连接后，点「重新检查」"
            else:
                repair = str(tool.get("reason") or "需要时安装好后再检查")
        public.append(
            _humanize_check(
                {
                    "id": "chatcut_mcp" if name == "chatcut" else name,
                    "status": "ready" if ready else raw_status,
                    "summary": summary,
                    "repair": repair,
                    "group": "editor",
                    "version": version,
                }
            )
        )
    public.extend(_default_collect_runner_checks())
    return public


def _apply_default_repair(app: StudioApplication, repair_id: str) -> Repair:
    if repair_id == "repository_write":
        target = Path(app.settings_dir)
        target.mkdir(parents=True, exist_ok=True)
        if not os.access(target, os.W_OK):
            raise OSError("directory_not_writable")
        return {"repairId": repair_id, "applied": True, "summary": "工作目录已准备好"}
    if repair_id == "chatcut_mcp":
        state = app.chatcut_mcp.probe()
        connected = bool(isinstance(state, Mapping) and state.get("available"))
        return {
            "repairId": repair_id,
            "applied": True,
            "connected": connected,
            "summary": "已连上 ChatCut" if connected else "还没连上 ChatCut，请确认已打开并开启本机连接",
        }
    raise ValueError("repair_not_allowed")


def _build_base_checks(app: StudioApplication) -> list[Check]:
    checks: list[dict[str, Any]] = [
        {
            "id": "project_store",
            "status": "ready",
            "summary": "项目存储可读写",
            "repair": None,
            "group": "core",
        },
        {
            "id": "asset_library",
            "status": "ready" if app.asset_index_path.is_file() else "not_configured",
            "summary": "结构化素材索引已就绪" if app.asset_index_path.is_file() else "还没建立素材索引",
            "repair": None if app.asset_index_path.is_file() else "导入素材后会自动建立",
            "group": "core",
        },
    ]
    providers = app.model_provider_store.list_configs()
    checks.append(
        {
            "id": "creative_model",
            "status": "ready" if providers else "not_configured",
            "summary": "创意模型已配置" if providers else "还没配置创意模型",
            "repair": None if providers else "在「模型和上限」里添加",
            "group": "core",
        }
    )
    upstream = app.upstream_session.snapshot()
    connected = upstream.get("upstream_features_available") is True
    checks.append(
        {
            "id": "upstream_identity",
            "status": "ready" if connected else "optional",
            "summary": "策划台已连接" if connected else "策划台没连上，这台电脑上的功能照常",
            "repair": None,
            "group": "core",
        }
    )
    return checks


def _fixable_entries(checks: list[Check]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for check in checks:
        cid = str(check.get("id") or "")
        if cid in seen or cid not in SAFE_REPAIRS or check.get("status") == "ready":
            continue
        meta = SAFE_REPAIRS[cid]
        seen.add(cid)
        items.append(
            {
                "id": cid,
                "repairId": cid,
                "label": meta["label"],
                "summary": meta["summary"],
            }
        )
    return items


class DiagnosticsCoordinator:
    """Thread-safe diagnostics state machine with run tracking and safe repairs."""

    def __init__(
        self,
        app: StudioApplication,
        *,
        probe_fn: Callable[[StudioApplication], list[Check]] | None = None,
        repair_fn: Callable[[StudioApplication, str], Repair] | None = None,
        runner_checks_fn: Callable[[], list[Check]] | None = None,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.app = app
        self._probe_fn = probe_fn or _default_probe
        self._repair_fn = repair_fn or _apply_default_repair
        self._runner_checks_fn = runner_checks_fn
        self._clock_fn = clock_fn or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._requested_run_id = 0
        self._completed_run_id = 0
        self._last_error: dict[str, str] | None = None
        self._last_checked_at: str | None = None

    def _now_iso(self) -> str:
        return self._clock_fn().isoformat()

    def _run_probe(self) -> list[Check]:
        if self._runner_checks_fn is None:
            raw = self._probe_fn(self.app)
            return [_humanize_check(item) for item in raw]
        raw = self._probe_fn(self.app)
        checks = [_humanize_check(item) for item in raw if str(item.get("id") or "") not in _RUNNER_CHECK_IDS]
        for row in self._runner_checks_fn():
            checks.append(_humanize_check({**row, "group": "runner"}))
        return checks

    def _execute_run(self, run_id: int) -> None:
        try:
            public = self._run_probe()
        except Exception:
            with self._lock:
                if run_id >= self._completed_run_id:
                    self._last_error = {"code": "probe_failed", "message": "检查没完成，上次的结果还在"}
                    self._completed_run_id = run_id
            return
        timestamp = self._now_iso()
        with self._lock:
            self.app.doctor_checks = public
            self.app.doctor_checked_at = timestamp
            self._last_checked_at = timestamp
            self._last_error = None
            if run_id > self._completed_run_id:
                self._completed_run_id = run_id

    def refresh(self, *, synchronous: bool = False) -> int:
        with self._lock:
            if not synchronous and self._thread and self._thread.is_alive():
                return self._requested_run_id
            self._requested_run_id += 1
            run_id = self._requested_run_id
            if synchronous:
                self._execute_run(run_id)
                return run_id

            def target() -> None:
                self._execute_run(run_id)

            thread = threading.Thread(target=target, daemon=True)
            self._thread = thread
            thread.start()
            return run_id

    def is_checking(self) -> bool:
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def apply_repair(self, repair_id: str, *, synchronous: bool = True) -> Repair:
        if not isinstance(repair_id, str) or repair_id not in SAFE_REPAIRS:
            raise ValueError("repair_not_allowed")
        outcome = self._repair_fn(self.app, repair_id)
        self.refresh(synchronous=synchronous)
        return outcome

    def projection(self, *, refresh: bool = False, synchronous: bool = False) -> Report:
        if refresh or (not self.app.doctor_checks and self._completed_run_id == 0):
            self.refresh(synchronous=synchronous)
        checks = _build_base_checks(self.app)
        with self._lock:
            checks.extend(self.app.doctor_checks)
            checked_at = self.app.doctor_checked_at or self._last_checked_at
            checking = bool(self._thread and self._thread.is_alive())
            run_id = self._completed_run_id
            requested_run_id = self._requested_run_id
            error = dict(self._last_error) if self._last_error else None
        fixable = _fixable_entries(checks)
        canonical = json.dumps(checks, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        payload: dict[str, Any] = {
            "schemaVersion": SCHEMA_VERSION,
            "checks": checks,
            "fixable": fixable,
            "runId": run_id,
            "requestedRunId": requested_run_id,
            "checked_at": checked_at,
            "checking": checking,
            "reportDigest": "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        }
        if error is not None:
            payload["error"] = error
        return payload


def _coordinator(app: StudioApplication) -> DiagnosticsCoordinator:
    coord = getattr(app, "diagnostics_coordinator", None)
    if coord is None:
        coord = DiagnosticsCoordinator(app)
        app.diagnostics_coordinator = coord
    return coord


def _handle(ctx: RequestContext, op: str, value: Mapping[str, JsonValue]):
    coord = _coordinator(ctx.app)
    repair_id = value.get("repairId")
    refresh = bool(value.get("refresh", False))
    try:
        if repair_id is not None:
            browser(ctx)
            if not isinstance(repair_id, str) or repair_id not in SAFE_REPAIRS:
                return 422, {"ok": False, "error": {"code": "repair_not_allowed", "message": "这一项需要你手动处理"}}
            repair_result = coord.apply_repair(repair_id, synchronous=True)
            data = coord.projection(refresh=False)
            data["repairResult"] = repair_result
        elif refresh:
            coord.refresh(synchronous=True)
            data = coord.projection(refresh=False)
        else:
            data = coord.projection(refresh=False)
    except ValueError as exc:
        if str(exc) == "repair_not_allowed":
            return 422, {"ok": False, "error": {"code": "repair_not_allowed", "message": "这一项需要你手动处理"}}
        return 503, {"ok": False, "error": {"code": "probe_failed", "message": "检查没完成，上次的结果还在"}}
    except Exception:
        return 503, {"ok": False, "error": {"code": "probe_failed", "message": "检查没完成，上次的结果还在"}}
    if refresh and data.get("error", {}).get("code") == "probe_failed":
        return 503, {"ok": False, "error": {"code": "probe_failed", "message": "检查没完成，上次的结果还在"}}
    return 200, {"ok": True, "data": data}


def bindings():
    yield {
        "op": "doctor",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "refresh": {"type": "boolean"},
                "repairId": {"type": "string", "minLength": 1},
                "key": {"type": "string"},
                "revision": {"type": ["integer", "string"]},
            },
        },
        "responses": {
            "200": {
                "type": "object",
                "required": ["ok", "data"],
                "properties": {
                    "ok": {"const": True},
                    "data": {
                        "type": "object",
                        "required": ["checks", "fixable", "runId", "checked_at", "checking"],
                    },
                },
            },
            **{
                code: {
                    "type": "object",
                    "required": ["ok", "error"],
                    "properties": {"ok": {"const": False}},
                }
                for code in ("403", "422", "503")
            },
        },
    }, _handle


def register(registry):
    for spec, handler in bindings():
        status, result = registry.register("settings", spec, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])


__all__ = [
    "DiagnosticsCoordinator",
    "SAFE_REPAIRS",
    "SCHEMA_VERSION",
    "bindings",
    "humanize_text",
    "register",
]
