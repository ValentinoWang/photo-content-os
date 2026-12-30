"""Desk commands shared by the Studio shell and the local client."""
from __future__ import annotations

from pathlib import Path
import re
import threading

from studio.desk import approvals, device, jobs
from studio.desk.sessions import DeskError
from studio.settings import desk_device

_DESK_CONNECT_LOCK = threading.Lock()
_DESK_CONNECT_INFLIGHT: set[str] = set()
_DESK_CONNECT_EXPIRED_CODES = frozenset({
    "expired",
    "code_expired",
    "device_code_expired",
    "challenge_expired",
})
_CONNECT_HAS_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_CONNECT_UNSAFE_REASON_RE = re.compile(
    r"phone_desk\.py|traceback|\b[a-z]+_[a-z0-9_]+\b|(?:/[A-Za-z0-9._-]+){2,}",
    re.IGNORECASE,
)


def _safe_connect_reason(raw: object, fallback: str) -> str:
    if not isinstance(raw, str):
        return fallback
    cleaned = " ".join(raw.splitlines()).strip()
    if not cleaned or len(cleaned) > 120:
        return fallback
    if not _CONNECT_HAS_HAN_RE.search(cleaned) or _CONNECT_UNSAFE_REASON_RE.search(cleaned):
        return fallback
    return cleaned.replace("稍后再跑", "等一会儿再试")


def _desk_connect(app):
    key = str(Path(app.store.state_dir).expanduser().resolve())
    with _DESK_CONNECT_LOCK:
        if key in _DESK_CONNECT_INFLIGHT:
            return 409, {
                "ok": False,
                "error": {"code": "connect_in_progress", "message": "正在连策划台，等这一次返回。"},
            }
        _DESK_CONNECT_INFLIGHT.add(key)
    try:
        from scripts.intake import phone_desk
        from studio.script_sheet import desk_port

        result = phone_desk.connect(
            state_dir=app.store.state_dir,
            desk_command=getattr(app, "planning_command", None),
        )
        code = str(result.get("code") or "")
        if result.get("ok") is True and code == "connected":
            desk_port.port_for(app).clear_link_cache()
            return 200, {
                "ok": True,
                "data": {"state": "connected", "expiresDate": str(result.get("expiresDate") or "")},
            }
        if code == "waiting_approval":
            return 200, {
                "ok": True,
                "data": {
                    "state": "waiting",
                    "url": str(result.get("url") or ""),
                    "userCode": str(result.get("userCode") or ""),
                },
            }
        if code == "device_not_paired":
            return 200, {
                "ok": True,
                "data": {
                    "state": "not_paired",
                    "message": _safe_connect_reason(result.get("message"), "先在制作台设置里填配对码。"),
                },
            }
        if code in _DESK_CONNECT_EXPIRED_CODES:
            return 200, {
                "ok": True,
                "data": {"state": "expired", "message": "过了时间，这组数字不能用了。"},
            }
        message = _safe_connect_reason(result.get("message"), "暂时连不上策划台，等一会儿再试。")
        if code in {"not_logged_in", "unauthenticated", "auth_expired", "token_expired"}:
            message = "策划台的登录过期了，点「再试一次」重新连。"
        elif code == "quota_exhausted":
            message = "策划台这个月的额度用完了。"
        elif code in {"rate_limited", "too_many_requests"}:
            message = "点得太快了，等一会儿再试。"
        elif code == "timeout":
            message = "等太久没回应，等一会儿再试。"
        elif code in {"retry_later", "service_unavailable", "upstream_unavailable", "desk_away"}:
            message = "暂时连不上策划台，等一会儿再试。"
        return 200, {
            "ok": True,
            "data": {
                "state": "error",
                "code": code or "connect_failed",
                "message": message,
            },
        }
    finally:
        with _DESK_CONNECT_LOCK:
            _DESK_CONNECT_INFLIGHT.discard(key)


def _selection(ctx, value):
    app = ctx.app
    project = value.get("projectId")
    decision = {k: value[k] for k in ("selectionRevision", "expectedBinding", "editor", "takes",
                                      "projectRevision") if k in value}
    if project:
        decision.update(selection_mode="existing", project_id=project)
    else:
        decision.update(selection_mode="created", title=value["title"])
    app.project_selection.submit(value["requestId"], dict(decision, confirmed=True))
    return {"requestId": value["requestId"], "cardState": "awaitingAck"}


def _handle(ctx, op, value):
    from studio.desk.runtime import decide

    app = ctx.app
    root = app.store.state_dir
    if op == "asks.decide":
        data = decide(ctx, value["askId"], value["decision"])
    elif op == "asks.list":
        data = {"items": approvals.list_asks(root)}
    elif op == "inbox.list":
        data = {"items": app.project_selection.list_cards()}
    elif op == "inbox.submit":
        data = _selection(ctx, value)
    elif op == "agent.show":
        data = desk_device.agent_view(root)
    elif op == "desk.connect":
        return _desk_connect(app)
    elif op == "agent.pair":
        try:
            data = device.pair_device(root, target=value["target"], deviceGrant=value["deviceGrant"])
        except DeskError as exc:
            if exc.code == "device_offline":
                raise DeskError(503, "agent_unavailable", "暂时无法确认策划台连接状态。") from exc
            raise
        if isinstance(data, dict) and "destination" in data:
            data = desk_device.normalize_agent_state(data)
    elif op in {"agent.open", "agent.stop"}:
        try:
            data = device.control_agent(root, verb="start" if op == "agent.open" else "stop")
        except DeskError as exc:
            if exc.code == "device_offline":
                raise DeskError(503, "agent_unavailable", "暂时无法确认策划台连接状态。") from exc
            raise
        if isinstance(data, dict) and "destination" in data:
            data = desk_device.normalize_agent_state(data)
    else:
        operation = {"jobs.show": jobs.show_job, "jobs.stop": jobs.stop_job,
                     "jobs.settle": jobs.settle_job, "jobs.resume": jobs.resume_job}[op]
        data = operation(app, value["jobId"])
        if data.get("charged") is None:
            return 200, {"ok": True, "data": data, "waiting": {"on": "user", "say":
                         "上次有一次调用不知道扣没扣费，接着做可能多花一次"}}
    if "limit" in value:
        data["items"] = data["items"][:value["limit"]]
    return 200, {"ok": True, "data": data}


def _bindings():
    text = {"type": "string", "minLength": 1}
    number = {"type": "integer", "minimum": 1}
    limit = {"limit": number}
    job = {"jobId": text}
    selection = {"requestId": text, "selectionRevision": number, "projectId": text, "title": text,
                 "projectRevision": number, "expectedBinding": {"type": ["object", "null"]},
                 "editor": text, "takes": {"type": "array"}}
    definitions = (
        ("jobs.show", "agent", job, ["jobId"]),
        ("jobs.stop", "agent", job, ["jobId"]),
        ("jobs.settle", "browser", job, ["jobId"]),
        ("jobs.resume", "approval", job, ["jobId"]),
        ("asks.list", "agent", limit, []),
        ("asks.decide", "browser", {"askId": text, "decision": {"enum": ["approve", "reject"]}},
         ["askId", "decision"]),
        ("inbox.list", "agent", limit, []),
        ("inbox.submit", "approval", selection, ["requestId", "selectionRevision"]),
        ("agent.show", "agent", {}, []),
        ("agent.open", "approval", {}, []),
        ("agent.stop", "approval", {}, []),
        ("agent.pair", "browser", {"target": text, "deviceGrant": text}, ["target", "deviceGrant"]),
        ("desk.connect", "browser", {}, []),
    )
    for op, authorization, fields, required in definitions:
        params = {"type": "object", "additionalProperties": False, "required": required,
                  "properties": {**fields, "key": text, "revision": {"type": ["integer", "string"]}}}
        if op == "inbox.submit":
            params["oneOf"] = [{"required": ["projectId", "projectRevision"]}, {"required": ["title"]}]
            params["dependentRequired"] = {"projectId": ["projectRevision"]}
        success = {"type": "object", "required": ["ok", "data"],
                   "properties": {"ok": {"const": True}, "data": {"type": "object"}}}
        failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
        yield dict(op=op, authorization=authorization, cost=False, stoppable=False, resumable=False,
                   parameters=params, responses={"200": success, **{str(code): failure for code in
                   (400, 403, 404, 409, 410, 422, 428, 500, 503)}}), _handle


def register(registry, bindings=()):
    for spec, handler in (*_bindings(), *bindings):
        status, result = registry.register("base", spec, handler)
        if status != 200:
            raise ValueError(result["error"]["code"])
