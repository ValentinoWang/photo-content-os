"""Desk commands shared by the Studio shell and the local client."""
from __future__ import annotations

from studio.desk import approvals, device, jobs
from studio.desk.sessions import DeskError
from studio.settings import desk_device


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
