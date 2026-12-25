"""Classify operations before any special transport or legacy handler runs."""
from __future__ import annotations

from studio.desk.sessions import DeskError

LEGACY_APPROVAL_KIND: dict[str, str] = {
    # 花钱
    "createDirectJob": "spend",
    "rewriteDirectShot": "spend",
    "reviseDirectShot": "spend",
    "lookDirectShot": "spend",
    "createDirectStyleDraft": "spend",
    "reviseDirectStyleDraft": "spend",
    "transcribeRoughcutShots": "spend",
    "runShotSelection": "spend",
    "mutateProjectDocument": "spend",
    # 拍板
    "confirmInboxPlan": "decide",
    "confirmStudioProjectSelection": "decide",
    "returnLocalVideo": "decide",
    "saveReviewDecision": "decide",
    # 丢东西
    "confirmMediaDeletion": "discard",
    "deleteProjects": "discard",
    "dismissDeletedProject": "discard",
}

SETTINGS_ONLY_OPS = frozenset({
    "updateActiveModel",
    "updateAnalysisBudget",
    "saveModelProvider",
    "probeModelProvider",
    "saveArchiveLifecycle",
    "addArchiveLocation",
    "pickArchiveFolder",
    "startSecondCopyVerify",
    "stopSecondCopyVerify",
    "pairUpstream",
    "refreshUpstream",
    "logoutUpstream",
    "probeChatCut",
    "confirmChatCut",
    "updateSetupState",
})

_LEGACY_ALLOWED_OPS = frozenset({
    "createProject", "updateProject", "previewInboxPlan", "confirmInboxPlan", "editLocalVideoWorkflow",
    "addProjectAsset", "recommendMediaDeletion", "confirmMediaDeletion", "restoreMediaDeletion",
    "mutateProjectDocument", "connectProjectWorkspace", "recordPublishing", "addProjectReference",
    "previewProjectDeletion", "deleteProjects", "restoreProjects", "restoreProject", "dismissDeletedProject",
    "confirmStudioProjectSelection", "saveReviewDecision", "runShotSelection", "reanalyzeMusic", "importMusic",
    "commandRoughcut", "stopRoughcutJob", "transcribeRoughcutShots", "createRoughcutDraft", "openRoughcutDraft",
    "createDirectJob", "rewriteDirectShot", "composeDirectVideo", "reviseDirectShot", "selectDirectShotVersion",
    "lookDirectShot", "saveDirectSample", "removeDirectSample", "adoptDirectRuleProposal",
    "rejectDirectRuleProposal", "createDirectStyleDraft", "reviseDirectStyleDraft",
    "saveEditingPreset", "uploadDirectNarration", "returnLocalVideo",
})


def legacy_approval_kind(op, value, params=None):
    kind = LEGACY_APPROVAL_KIND.get(op)
    if kind is None:
        return None
    if op == "runShotSelection":
        return kind if value.get("action") != "stop" else None
    if op == "mutateProjectDocument":
        return kind if (params or {}).get("action") == "ai-patch" else None
    if op == "saveReviewDecision":
        return kind if value.get("confirm") else None
    return kind


def is_trusted_web(ctx, op):
    actor = requester(ctx)
    if actor != "local":
        return False
    session = ctx.approval_session()
    if session is not None:
        try:
            session.browser(ctx.headers)
            return True
        except DeskError:
            pass
    if op == "returnLocalVideo":
        return bool(ctx.app.video_workflow.allowed_origin(ctx.headers.get("Origin")))
    return False


def denied():
    return DeskError(403, "denied", "请在这台电脑的工作台上确认。")


def requester(ctx):
    identity = ctx.headers.get("X-Desk-Agent")
    auth = ctx.headers.get("Authorization")
    if identity is None and auth is None:
        return "local"
    sessions = ctx.approval_session()
    if not identity or not auth or not sessions or not auth.startswith("Bearer "):
        raise denied()
    try:
        valid = sessions.verify_agent(identity, auth[7:])
    except ValueError:
        raise denied() from None
    if not valid:
        raise denied()
    return "agent:" + identity


def browser(ctx):
    session = ctx.approval_session()
    if session is None or requester(ctx) != "local":
        raise denied()
    try:
        return session.browser(ctx.headers)
    except DeskError as exc:
        raise denied() from exc


def authorize(ctx, op):
    """DeskHooks entry. A client cannot select a principal in a request body."""
    actor = requester(ctx)
    spec = ctx.app.registry.specification(op)
    if spec:
        mode = spec["authorization"]
        if mode in {"browser", "browser_only", "admin"} or op.startswith(("settings.", "config.", "model.", "budget.")):
            browser(ctx)
        elif mode not in {"agent", "local", "approval", "ask"} or (mode == "local" and actor != "local"):
            raise denied()
        return
    if "op" in ctx.params:
        raise denied()
    if op == "returnFromConcatDesktop":
        if actor != "local" or not ctx.headers.get("X-Concat-Return-Nonce"):
            raise denied()
        return
    if ctx.method == "GET":
        if ctx.path.startswith("/api/settings"):
            # Same-origin GETs need not carry Origin. Still verify Host and the cookie.
            session = ctx.approval_session()
            if actor != "local" or not session:
                raise denied()
            session.browser({"Host": ctx.headers.get("Host"), "Cookie": ctx.headers.get("Cookie", ""),
                             "Origin": ctx.headers.get("Origin", session.origin)})
        return
    if op in SETTINGS_ONLY_OPS:
        browser(ctx)
    elif op not in _LEGACY_ALLOWED_OPS:
        raise denied()


def needs_approval(op, value, spec, *, params=None):
    if spec and (spec["cost"] or spec["authorization"] in {"approval", "ask"}):
        return True
    if not spec:
        return legacy_approval_kind(op, value, params) is not None
    if op == "works.add":
        return bool(value.get("projectId") or value.get("selectionId"))
    if op == "footage.job":
        return False
    if spec.get("legacy") and legacy_approval_kind(spec["legacy"], value, params) is not None:
        return True
    # Downstream owners may add fine-grained routes. Sensitive verbs are never exempted
    # by a generic agent/browser declaration, including nested command actions.
    verbs = {"bind", "select", "pick", "star", "favorite", "archive", "move", "trash", "delete",
             "remove", "evict", "overwrite", "replace", "finalize", "publish", "return", "submit",
             "deliver", "charge", "approve", "adopt", "confirm", "rewrite", "revise"}
    return (op.split(".")[-1] in verbs and op != "folders.pick"
            or any(isinstance(value.get(k), str) and value[k] in verbs for k in ("action", "verb")))
