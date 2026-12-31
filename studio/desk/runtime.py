"""Bind an authenticated request, its exact quote and one durable execution."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from contextvars import ContextVar
from dataclasses import replace

from scripts.media import read_json_object, stable_json_hash
from studio.desk import approvals, jobs
from studio.desk.bindings import freeze_selection
from studio.desk.policy import browser, denied, is_trusted_web, legacy_approval_kind, needs_approval, requester
from studio.desk.sessions import DeskError, _locked
from studio.project_store import ProjectStoreError
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Callable, TypedDict

    class ExecutionContext(TypedDict):
        job_id: str
        ask_id: str | None
        execution_id: str
        report_progress: Callable[..., None]
        should_stop: Callable[[], bool]


_EXECUTION: ContextVar[dict | None] = ContextVar("desk_execution", default=None)
_QUOTE_DIGEST: ContextVar[str | None] = ContextVar("desk_quote_digest", default=None)
_READ_ONLY_NO_RECEIPT = frozenset({
    "jobs.show", "agent.show", "asks.list", "inbox.list", "shell.context",
    "works.list", "works.show", "assets.list", "assets.show", "assets.thumbnail",
    "assets.segments", "footage.list", "folders.pick",
    "footage.desk", "footage.clean.list",
    "script.show", "script.compare",
})


def current_quote_digest() -> str | None:
    return _QUOTE_DIGEST.get()


def current_execution() -> ExecutionContext | None:
    return _EXECUTION.get()


def _changed():
    return DeskError(409, "version_changed", "内容已经变化，请重新读取。")


def _invalid():
    return DeskError(503, "receipt_unreadable", "无法读取操作记录，请先核对上一次的结果。")


def guard_stream(ctx, stream):
    """Bind binary approvals to the bytes, length and handoff identity without buffering."""
    expected = ctx.headers.get("X-Content-SHA256", "")
    if not re.fullmatch("[0-9a-f]{64}", expected):
        raise denied()
    length = int(ctx.headers.get("Content-Length", "0"))
    if length <= 0:
        raise denied()
    digest = hashlib.sha256()

    class Reader:
        remaining = length

        def read(self, size):
            chunk = stream.read(min(size, self.remaining))
            self.remaining -= len(chunk)
            digest.update(chunk)
            if self.remaining == 0 and digest.hexdigest() != expected:
                raise _changed()
            return chunk

        def __getattr__(self, name):
            return getattr(stream, name)

    return {"length": length, "sha256": expected, "identity": ctx.headers.get("X-Video-Identity"),
            "contentType": ctx.headers.get("Content-Type")}, Reader()


def _snapshot(app, op, params, value):
    """Re-read mutable facts rather than trusting the submitted revision or price."""
    facts = {}
    project_id = params.get("projectId") or value.get("projectId") or value.get("project_id")
    if project_id and op != "dismissDeletedProject":
        try:
            current = app.store.get_project(project_id)["revision"]
        except ProjectStoreError as exc:
            raise _changed() from exc
        expected = value.get("projectRevision", value.get("expectedRevision"))
        if expected is not None and (type(expected) is not int or expected != current):
            raise _changed()
        facts["project"] = current
    if op == "deleteProjects":
        ids, revisions = value.get("projectIds"), value.get("expectedRevisions")
        if (not isinstance(ids, list) or not ids or not isinstance(revisions, dict)
                or not all(isinstance(item, str) for item in ids)
                or value.keys() - {"projectIds", "expectedRevisions", "moveFolders", "folderProjectIds"}):
            raise DeskError(400, "body_invalid", "请选择要删除的作品。")
        wanted = set(ids)
        facts["projects"] = {p["id"]: p["revision"] for p in app.store.list_projects() if p["id"] in wanted}
        if facts["projects"].keys() != wanted or facts["projects"] != revisions:
            raise _changed()
    if op in {"inbox.submit", "confirmStudioProjectSelection"}:
        request_id = params.get("requestId") or value["requestId"]
        card = next((item for item in app.project_selection.list_cards() if item["requestId"] == request_id), None)
        if card and card["cardState"] == "expired":
            raise DeskError(409, "video_selection_expired", "这条选项目请求已过期")
        check_revision = op == "inbox.submit" or "selectionRevision" in value
        check_binding = op == "inbox.submit" or "expectedBinding" in value
        if (not card or card["cardState"] != "pending"
                or (check_revision and card["selectionRevision"] != value.get("selectionRevision"))
                or (check_binding and card.get("expectedBinding") != value.get("expectedBinding"))):
            raise DeskError(409, "video_identity_stale", "交来的稿子有变化，请重新读取。")
        facts["card"] = card
        if project_id:
            choice = app.video_editor_choice(project_id)
            if value.get("editor", choice["editor"]) != choice["editor"]:
                raise _changed()
            folder = app.store.local_workspace_path(project_id)
            facts["editor"] = choice
            if "takes" in value and not isinstance(value["takes"], list):
                raise DeskError(422, "video_source_unavailable", "请选择有效的录像列表。")
            facts["sources"] = freeze_selection(folder, value.get("takes"), state_dir=app.store.state_dir)
    if op == "jobs.resume":
        facts["job"] = jobs.show_job(app, value["jobId"])
        if facts["job"]["charged"] is None:
            raise jobs.JobError("charge_unknown", 409)
    return facts


def _quote(app, intent):
    op, value, params = intent["op"], intent["input"], intent["params"]
    facts = _snapshot(app, op, params, value)
    spec = app.registry.specification(op)
    if not spec and not intent["legacy"]:
        raise denied()
    targets = list(params.values()) + [value[k] for k in ("projectId", "requestId", "jobId", "assetId")
                                        if isinstance(value.get(k), str)]
    if op == "deleteProjects":
        targets = value["projectIds"]
    calls = cap = 0
    if intent["legacy"] and legacy_approval_kind(op, value, params) == "spend":
        if op == "mutateProjectDocument" and params.get("action") == "ai-patch":
            calls, cap = 1, None
        else:
            calls = cap = None
    revision = facts.get("project", value.get("selectionRevision", intent["revision"]))
    if spec and spec["cost"]:
        quote_fn = app.registry.quote_handler(op)
        if quote_fn is not None:
            dynamic = quote_fn(app, value)
            if dynamic is None:
                return None
            if not isinstance(dynamic, dict):
                raise DeskError(503, "quote_unavailable", "暂时无法核实调用次数和费用上限。")
            calls = dynamic.get("calls")
            cap = dynamic.get("cap")
            targets = dynamic.get("targets", targets)
            digest = dynamic.get("digest", stable_json_hash([intent, facts]))
            revision = dynamic.get("revision", revision)
            result = dict(actor=intent["actor"], op=op, targets=targets, revision=revision, key=intent["key"],
                          digest=digest, calls=calls, cap=cap)
            if "frames" in dynamic:
                result["frames"] = dynamic["frames"]
            if "via" in dynamic:
                result["via"] = dynamic["via"]
            billing = dynamic.get("billing")
            if billing is None and op == "footage.draft":
                billing = getattr(getattr(app, "footage_vision", None), "billing", None)
            if billing is not None:
                result["billing"] = billing
            skipped = dynamic.get("skipped")
            if isinstance(skipped, list) and skipped:
                result["skipped"] = skipped
            return result
        calls, cap = spec.get("calls"), spec.get("cap")
        if calls is None or cap is None:
            raise DeskError(503, "quote_unavailable", "暂时无法核实调用次数和费用上限。")
    return dict(actor=intent["actor"], op=op, targets=targets, revision=revision, key=intent["key"],
                digest=stable_json_hash([intent, facts]), calls=calls, cap=cap)


def propose_operation(app, op, value, *, key):
    """Create a pending ask initiated by Studio itself, executed via _launch once approved."""
    if not isinstance(op, str) or not isinstance(value, dict) or not isinstance(key, str) or not key.strip():
        raise DeskError(400, "invalid_parameters", "请检查发起确认的参数。")
    revision = value.get("revision", value.get("expectedRevision", 0))
    intent = {
        "actor": "local",
        "op": op,
        "params": {},
        "path": "/api/desk/run/" + op,
        "input": value,
        "revision": revision,
        "key": key,
        "legacy": False,
    }
    spec = app.registry.specification(op)
    if not spec or not spec.get("cost"):
        return {"free": True}
    quote_data = _quote(app, intent)
    if quote_data is None:
        return {"free": True}
    root = app.store.state_dir
    ask_id = approvals.ask_identity("local", key)
    saved = approvals.read_ask(root, ask_id, creating=True)
    if saved and stable_json_hash(saved.get("intent")) != stable_json_hash(intent):
        raise _changed()
    if saved and saved["state"] != "pending":
        ask = approvals._result(saved)
    else:
        ask = approvals.request_ask(root, **quote_data, intent=intent)
    record = saved or approvals.read_ask(root, ask_id)
    quote_info = json.loads(record["quote"])
    ask_out = {
        **ask,
        "op": quote_info["op"],
        "calls": quote_info["calls"],
        "cap": quote_info["cap"],
        "expiresAt": record["expiresAt"],
    }
    for opt in ("frames", "via", "billing"):
        if opt in quote_info:
            ask_out[opt] = quote_info[opt]
    return {"free": False, "ask": ask_out}


def _launch(ctx, intent, execution_id, quoted, ask_id=None):
    """Only enqueue here. Never run a command inside the decision lock."""
    if intent["legacy"]:
        # Existing readers own their request streams. Only an identical retry can claim this ticket.
        return {"state": "authorized", "executionId": execution_id}
    app = ctx.app
    job_id = "desk-" + execution_id
    args = dict(kind="desk", inputRevision=intent["revision"], key=execution_id, jobId=job_id)
    spec = app.registry.specification(intent["op"]) or {}
    can_stop = bool(app.registry.quote_handler(intent["op"]) is not None or spec.get("stoppable"))
    jobs.start_job(app, **args, owner={"pid": os.getpid()},
                   stepReceipt={"state": "running", "step": "正在处理", "canStop": can_stop})
    op, value = intent["op"], intent["input"]
    request = replace(ctx, headers={}, path=intent["path"], params={"op": op}, query="")
    last_progress = {}

    def report_progress(**progress):
        step = progress.pop("step", "正在处理")
        last_progress.clear()
        last_progress.update(progress)
        jobs.start_job(app, **args, stepReceipt={
            "state": "running", "step": step, "progress": dict(progress), "canStop": True,
        })

    def run():
        try:
            qtoken = _QUOTE_DIGEST.set(json.loads(quoted).get("digest"))
            try:
                current_quote = _quote(app, intent)
            finally:
                _QUOTE_DIGEST.reset(qtoken)
            if current_quote is None or approvals._quote(current_quote) != quoted:
                raise _changed()
            token = _EXECUTION.set({
                "job_id": job_id,
                "ask_id": ask_id,
                "execution_id": execution_id,
                "report_progress": report_progress,
                "should_stop": lambda: jobs.is_stopping(app, job_id),
            })
            try:
                status, body = app.registry.dispatch(request, op, value)
            finally:
                _EXECUTION.reset(token)
            if status >= 400:
                err = body.get("error") or {}
                code = err.get("code", "operation_failed")
                msg = err.get("message") or "操作没有完成。"
                exc = DeskError(status, code, msg)
                if "reviewRecovery" in err:
                    exc.review_recovery = err["reviewRecovery"]
                raise exc
            data = body.get("data", {})
            if isinstance(data, dict) and data.get("stopped"):
                receipt = dict(state="stopped", step="已停下", result=data)
                if last_progress:
                    receipt["progress"] = dict(last_progress)
                jobs.start_job(app, **args, stepReceipt=receipt)
                return
            if jobs.is_stopping(app, job_id):
                return
            receipt = dict(state="done", step="已完成", result=data)
            if last_progress:
                receipt["progress"] = dict(last_progress)
        except Exception as exc:
            logging.getLogger(__name__).exception("执行失败 %s", op)
            code = getattr(exc, "code", "operation_failed")
            step_msg = str(exc) if isinstance(exc, DeskError) and code == "charge_unknown" else "操作没有完成，请核对记录。"
            receipt = dict(state="failed", step=step_msg, result={"code": code})
            if app.registry.specification(op)["cost"]:
                receipt["charged"] = None
            recovery = getattr(exc, "review_recovery", None)
            if last_progress or recovery is not None:
                merged = dict(last_progress)
                if recovery is not None:
                    merged["reviewRecovery"] = recovery
                receipt["progress"] = merged
        jobs.start_job(app, **args, stepReceipt=receipt)

    threading.Thread(target=run, name=job_id, daemon=True).start()
    return {"jobId": job_id}


def decide(ctx, ask_id, decision):
    actor = browser(ctx)
    session = ctx.approval_session()
    record = approvals.read_ask(session.state_dir, ask_id)
    intent = record.get("intent")

    def current():
        if not isinstance(intent, dict):
            raise _invalid()
        qtoken = _QUOTE_DIGEST.set(json.loads(record["quote"]).get("digest"))
        try:
            quoted = _quote(ctx.app, intent)
        finally:
            _QUOTE_DIGEST.reset(qtoken)
        if quoted is None:
            raise _changed()
        return quoted

    return approvals.decide_once(session, ask_id, actor=actor, decision=decision, current=current,
                                 execute=lambda execution: _launch(ctx, intent, execution, record["quote"], ask_id=ask_id))


def _claim(root, actor, key, digest):
    """Persist the claim before effects. Pending survives interruption and cannot auto-retry."""
    path = root / "desk-receipts" / (stable_json_hash([actor, key]) + ".json")
    with _locked(path):
        try:
            record = read_json_object(path, error=lambda _: _invalid())
        except UnicodeError as exc:
            raise _invalid() from exc
        except DeskError as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise
        else:
            if record.get("digest") != digest:
                raise _changed()
            if record.get("state") == "started":
                raise DeskError(409, "in_progress", "上次操作还没有回执，请先核对结果。")
            if type(record.get("status")) is not int or not isinstance(record.get("body"), dict):
                raise _invalid()
            return (record["status"], record["body"]), None
        approvals._save(path, {"digest": digest, "state": "started"})

    def finish(status, body):
        approvals._save(path, {"digest": digest, "status": status, "body": body})

    return None, finish


def run_operation(ctx, op, value, *, legacy=False, capture=None):
    """Gate registered and old routes alike. Only a legacy handler may continue with None."""
    app = ctx.app
    spec = None if legacy else app.registry.specification(op)
    if not legacy:
        failure = app.registry.validate(op, value)
        if failure:
            return failure
    actor = requester(ctx)
    key = ctx.headers.get("Idempotency-Key") or value.get("key")
    if op == "returnFromConcatDesktop":
        key = "concat-" + stable_json_hash(value["nonce"])
    if key and (not isinstance(key, str) or value.get("key", key) != key):
        raise _changed()
    revision = value.get("revision", value.get("expectedRevision", ctx.headers.get("X-Project-Revision", 0)))
    if "X-Project-Revision" in ctx.headers and str(revision) != ctx.headers["X-Project-Revision"]:
        raise _changed()
    if op == "asks.decide":
        return app.registry.dispatch(ctx, op, value)
    params = {k: v for k, v in ctx.params.items() if k != "op"}
    kind = legacy_approval_kind(op, value, params) if legacy else None
    protected = needs_approval(op, value, spec, params=params)
    if legacy and not protected and op != "returnFromConcatDesktop":
        return None
    if any(field in value for field in ("actor", "approved", "skipApproval", "agentToken")):
        raise denied()
    if legacy and protected and kind in {"decide", "discard"} and is_trusted_web(ctx, op):
        protected = False
    if not legacy and protected and not spec["cost"] and is_trusted_web(ctx, op):
        protected = False
    if not legacy and not protected and (
        op in _READ_ONLY_NO_RECEIPT
        or (spec is not None and spec.get("readOnly") is True)
        or (op == "footage.tell" and not value.get("allowModel"))
    ):
        return app.registry.dispatch(ctx, op, value)
    digest = stable_json_hash([op, ctx.path, params, value, revision])
    root = app.store.state_dir
    if protected:
        explicit_key = bool(key)
        key = key or digest
        intent = dict(actor=actor, op=op, params=params, path=ctx.path, input=value, revision=revision,
                      key=key, legacy=legacy)
        ask_id = approvals.ask_identity(actor, key)
        supplied = ctx.headers.get("X-Desk-Ask-Id")
        quote_data = None
        if not legacy and spec and spec["cost"] and app.registry.quote_handler(op) is not None:
            prior_digest = None
            if explicit_key:
                prior = approvals.read_ask(root, ask_id, creating=True)
                if prior:
                    if stable_json_hash(prior.get("intent")) != stable_json_hash(intent):
                        raise _changed()
                    if prior["state"] != "pending":
                        ask = approvals._result(prior)
                        if ask["state"] == "rejected":
                            raise denied()
                        if ask["state"] != "completed":
                            raise jobs.JobError("charge_unknown", 409)
                        return 200, {"ok": True, "data": ask}
                    prior_digest = json.loads(prior["quote"]).get("digest")
            qtoken = _QUOTE_DIGEST.set(prior_digest)
            try:
                quote_data = _quote(app, intent)
            except DeskError as exc:
                recovery = getattr(exc, "review_recovery", None)
                if recovery is not None:
                    return exc.status, {"ok": False, "error": {
                        "code": exc.code, "message": str(exc), "reviewRecovery": recovery,
                    }}
                raise
            finally:
                _QUOTE_DIGEST.reset(qtoken)
            if quote_data is None:
                return app.registry.dispatch(ctx, op, value)
            if not explicit_key:
                key_parts = [digest, quote_data["digest"], quote_data["revision"],
                             quote_data["calls"], quote_data["cap"],
                             quote_data.get("frames"), quote_data.get("via"),
                             quote_data.get("billing")]
                if "skipped" in quote_data:
                    key_parts.append(quote_data["skipped"])
                key = stable_json_hash(key_parts)
                intent["key"] = key
                quote_data["key"] = key
                ask_id = approvals.ask_identity(actor, key)
        if supplied and supplied != ask_id:
            raise _changed()
        saved = approvals.read_ask(root, ask_id, creating=True)
        if saved and stable_json_hash(saved.get("intent")) != stable_json_hash(intent):
            raise _changed()
        if saved and saved["state"] != "pending":
            ask = approvals._result(saved)
        else:
            if quote_data is None:
                quote_data = _quote(app, intent)
            ask = approvals.request_ask(root, **quote_data, intent=intent)
        if ask["state"] == "pending":
            record = saved or approvals.read_ask(root, ask_id)
            quote_info = json.loads(record["quote"])
            ask_payload = {
                "op": quote_info["op"],
                "calls": quote_info["calls"],
                "cap": quote_info["cap"],
                "expiresAt": record["expiresAt"],
            }
            for opt in ("frames", "via", "billing", "skipped"):
                if opt in quote_info:
                    ask_payload[opt] = quote_info[opt]
            return 428, {
                "ok": False,
                **ask,
                "ask": ask_payload,
                "error": {"code": "approval_required", "message": "请在本机工作台确认这次操作。"},
            }
        if ask["state"] == "rejected":
            raise denied()
        if ask["state"] != "completed":
            raise jobs.JobError("charge_unknown", 409)
        if not legacy:
            return 200, {"ok": True, "data": ask}
        key = ask["executionId"]
    if key:
        replay, finish = _claim(root, actor, key, digest)
        if replay:
            return replay
        if legacy:
            capture(finish)
            if protected:
                if saved is None:
                    saved = approvals.read_ask(root, ask_id)
                approvals._check_time(saved["expiresAt"])
                if approvals._quote(_quote(app, intent)) != saved["quote"]:
                    raise _changed()
        else:
            try:
                result = app.registry.dispatch(ctx, op, value)
            except DeskError as exc:
                finish(exc.status, {"ok": False, "error": {"code": exc.code, "message": str(exc)}})
                raise
            except jobs.JobError as exc:
                finish(exc.http_status, {"ok": False, "error": {"code": exc.code, "message": "任务暂时无法处理。"}})
                raise
            finish(*result)
            return result
    if not legacy:
        return app.registry.dispatch(ctx, op, value)
    return None
