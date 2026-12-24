"""Loopback-only mediapilot-desk client. Studio owns all execution and decisions."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from studio.desk.registry import CATALOG_PATH, RUN_PATH
from studio.desk.sessions import DeskError, _locked, agent_token


def _state():
    return Path.home() / ".photo-content-os" / "studio"


def _invalid():
    return DeskError(400, "invalid_parameters", "请检查命令和填写的内容。")


def _unreadable():
    return DeskError(502, "invalid_response", "无法读取工作台的回复，请稍后再试。")


def _invalid_number(_):
    raise _unreadable()


def _request(port, path, *, body=None, headers=None, timeout=10):
    # No proxy, redirects, cookie jar or catalog-supplied URL.
    with closing(HTTPConnection("127.0.0.1", port, timeout=timeout)) as client:
        payload = None if body is None else json.dumps(body, allow_nan=False).encode()
        method = "POST" if body is not None or path == "/_studio/open" else "GET"
        client.request(method, path, payload, headers or {})
        response = client.getresponse()
        if path == "/_studio/open":
            if response.status != 204:
                raise DeskError(response.status, "browser_unavailable", "无法打开本机浏览器。")
            return 204, {"ok": True}
        try:
            value = json.loads(response.read(), parse_constant=_invalid_number)
        except (ValueError, UnicodeError) as exc:
            raise _unreadable() from exc
        if not isinstance(value, dict) or 300 <= response.status < 400:
            raise _unreadable()
        return response.status, value


def _ready(port):
    try:
        status, health = _request(port, "/api/health", timeout=1)
    except ConnectionRefusedError:
        return False
    if (status != 200 or health.get("ok") is not True or health.get("status") != "ready"
            or health.get("localOnly") is not True):
        raise _unreadable()
    return True


def _spawn(port):
    script = Path(__file__).resolve().parents[2] / "scripts" / "launch_studio.py"
    return subprocess.Popen(
        [sys.executable, str(script), "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=sys.platform != "win32",
        creationflags=subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0,
    )


def _ensure_studio(port):
    if _ready(port):
        return
    with _locked(_state() / "launch"):
        if _ready(port):
            return
        child = _spawn(port)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if _ready(port):
                return
            if child.poll() is not None:
                raise DeskError(503, "startup_failed", "工作台未能启动，请检查安装。")
            time.sleep(0.1)
        raise DeskError(503, "startup_timeout", "工作台还没有准备好，请稍后再试。")


def command_spec(operation):
    """Project one B01 entry into the common help and dispatch surface."""
    op = operation["op"]
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", op):
        return None
    name = operation.get("command", op.replace(".", " ")).removeprefix("desk ")
    words = name.split()
    groups = {"works", "footage", "photos", "shots", "cut", "film", "script", "speech",
              "direct", "music", "clips", "assets", "inbox", "jobs", "agent", "asks"}
    verbs = {"list", "show", "add", "draft", "submit", "open", "stop", "restore"}
    if name not in {"status", "doctor"} and not (
        len(words) == 2 and words[0] in groups and words[1] in verbs
        and (words[0] != "asks" or words[1] == "list")
    ):
        return None
    if (operation["authorization"] in {"browser", "browser_only", "admin"}
            or op.split(".")[0] in {"settings", "config", "budget", "model", "pairing"}):
        return None
    schema = operation["parameters"]
    forbidden = {"approve", "approved", "confirm", "confirmed", "decision", "actor", "agenttoken",
                 "autoconfirm", "autoapprove", "skipapproval", "yes", "force", "budget", "apikey", "unpair"}
    if any(re.sub("[-_]", "", key).lower() in forbidden for key in (*op.split("."), *schema.get("properties", {}))):
        return None
    return dict(command=name, **{key: operation[key] for key in (
        "op", "parameters", "authorization", "cost", "stoppable", "resumable"
    )})


def help_json(catalog):
    if catalog.get("ok") is not True or not isinstance(catalog.get("operations"), list):
        raise _unreadable()
    return {"commands": [spec for item in catalog["operations"] if (spec := command_spec(item))]}


def _parse(spec, args):
    schema = spec["parameters"]
    properties = schema.get("properties", {})
    flags = {"--" + re.sub(r"(?<!^)([A-Z])", r"-\1", k).lower().replace("_", "-"): k
             for k in properties if k != "key"}
    value = {}
    positional = []
    it = iter(args)
    for arg in it:
        if not arg.startswith("--"):
            positional.append(arg)
            continue
        flag, equals, raw = arg.partition("=")
        key = flags.get(flag)
        if key is None or key in value:
            raise _invalid()
        kind = properties[key].get("type", "string")
        if not equals:
            raw = "true" if kind == "boolean" else next(it, None)
        if raw is None or raw.startswith("--"):
            raise _invalid()
        try:
            value[key] = raw if kind == "string" else json.loads(raw)
        except ValueError as exc:
            raise _invalid() from exc
    remaining = [k for k in schema.get("required", []) if k != "key" and k not in value]
    if len(positional) > len(remaining):
        raise _invalid()
    value.update(zip(remaining, positional))
    if "limit" in properties:
        value.setdefault("limit", 20)
        if type(value["limit"]) is not int or value["limit"] <= 0:
            raise _invalid()
    try:
        canonical = json.dumps([spec["op"], value], sort_keys=True, allow_nan=False)
    except ValueError as exc:
        raise _invalid() from exc
    key = hashlib.sha256(canonical.encode()).hexdigest()
    if "key" in properties:
        value["key"] = key
    if not Draft202012Validator(schema).is_valid(value):
        raise _invalid()
    return value, key


def _check_output(value, token) -> bool:
    """Reject secrets, redact objects in place and flag paths for the nearest named field."""
    if isinstance(value, dict):
        omitted = []
        for name, item in value.items():
            if (name in {"csrfToken", "agentToken", "cookie", "ticket"}
                    or token in name or "/_studio/session#" in name):
                raise _unreadable()
            if _check_output(item, token):
                omitted.append(name)
        if omitted:
            for name in omitted:
                del value[name]
            existing = value.setdefault("omitted", [])
            if not isinstance(existing, list):
                raise _unreadable()
            existing.extend(name for name in omitted if name not in existing)
    elif isinstance(value, list):
        # A path in a bare array must not hide a credential later in that array.
        omit = False
        for item in value:
            if _check_output(item, token):
                omit = True
        return omit
    elif isinstance(value, str):
        if token in value or "/_studio/session#" in value:
            raise _unreadable()
        if re.match(r"^/(?:api|media|covers?|samples?|previews?)/", value):
            return False
        return value.startswith(("/", "\\")) or bool(re.match(r"^[A-Za-z]:[\\/]", value))
    return False


def _run(port, argv):
    if not argv:
        return _request(port, "/_studio/open", headers={"Origin": f"http://127.0.0.1:{port}"})
    identity = "mediapilot-desk"
    token = agent_token(_state(), identity)
    headers = {"Authorization": "Bearer " + token, "X-Desk-Agent": identity}
    status, catalog = _request(port, CATALOG_PATH, headers=headers)
    if status != 200:
        _check_output(catalog, token)
        return status, catalog
    help_data = help_json(catalog)
    if argv in (["help"], ["help", "--json"], ["--help"]):
        _check_output(help_data, token)
        return 200, {"ok": True, "data": help_data}
    args = [a for a in argv if a != "--json"]
    matches = [c for c in help_data["commands"] if args[:len(c["command"].split())] == c["command"].split()]
    if len(matches) != 1:
        raise _invalid()
    spec = matches[0]
    value, key = _parse(spec, args[len(spec["command"].split()):])
    status, bootstrap = _request(port, "/api/bootstrap")
    if status != 200:
        _check_output(bootstrap, token)
        return status, bootstrap
    if bootstrap.get("ok") is not True or not bootstrap.get("csrfToken"):
        raise _unreadable()
    headers.update({"Content-Type": "application/json", "X-Content-OS-CSRF": bootstrap["csrfToken"],
                    "Idempotency-Key": key})
    path = RUN_PATH.format(op=spec["op"])
    try:
        status, body = _request(port, path, headers=headers, body=value)
        if not body or ("ok" in body and type(body["ok"]) is not bool):
            raise _unreadable()
        _check_output(body, token)
    except (HTTPException, OSError, DeskError):
        if spec["cost"]:
            raise DeskError(503, "charge_unknown", "费用还没核实，请先查看记录。") from None
        raise
    if spec["cost"] and status >= 500 and not body.get("error"):
        raise DeskError(503, "charge_unknown", "费用还没核实，请先查看记录。")
    if spec["command"].endswith(" list") or spec["command"] == "status":
        data = body.get("data", body)
        limit = value.get("limit", 20)
        if isinstance(data, list):
            body["data"] = data[:limit]
        elif isinstance(data, dict):
            for field, items in list(data.items()):
                if isinstance(items, list) and field not in {"next", "failed", "omitted"} and len(items) > limit:
                    data[field] = items[:limit]
                    data["truncated"] = True
    return status, body


def _result(status, body, port):
    meta = {"ok", "error", "next", "waiting", "cost"}
    data = body.get("data", {k: v for k, v in body.items() if k not in meta})
    fields = data if isinstance(data, dict) else {}
    if isinstance(data, dict) and body.get("askId"):
        data.setdefault("askId", body["askId"])
    result = dict(ok=False, data=data, next=body.get("next", []), waiting=body.get("waiting"), cost=body.get("cost"))
    waiting = result["waiting"] or {}
    error = body.get("error") or {}
    code = error.get("code", "operation_failed")
    if status == 207 or fields.get("failed"):
        result["ok"] = True
        return 6, result
    if (status == 428 or code in {"approval_required", "cost_approval_required", "needs_user"}
            or waiting.get("on") == "user"
            or (fields.get("askId") and fields.get("state") == "pending")):
        result["waiting"] = {"on": "user", "say": "请在本机工作台确认。", "url": f"http://127.0.0.1:{port}/",
                             **waiting}
        result["ok"] = True
        return 4, result
    if status >= 400 or body.get("ok") is False or error:
        retry = "never"
        if code in {"revision_conflict", "version_changed", "ask_changed", "stale_batch"}:
            code, retry = "version_changed", "reread"
            exit_code, say = 5, "内容刚被改过，请重新读取。"
        elif code == "charge_unknown":
            exit_code, say, retry = 5, "费用还没核实，请先查看记录。", "reconcile"
        elif status in {401, 403} or code in {"unauthenticated", "forbidden", "denied", "revoked"}:
            exit_code, say = 3, "没有这项权限，请检查授权。"
        elif status in {400, 404, 422}:
            exit_code, say = 2, "请检查命令和填写的内容。"
        else:
            exit_code, say = 5, "工作台暂时无法处理，请稍后再试。"
            retry = "later"
        result["error"] = dict(code=code, say=error.get("say", say), retry=retry)
        return exit_code, result
    if fields.get("jobId") and (status == 202 or fields.get("state") in {None, "queued", "running", "stopping"}
                                or waiting.get("on") == "job"):
        result["waiting"] = waiting or {"on": "job", "say": "正在处理，请稍后查看进度。"}
        job_id = fields["jobId"]
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", job_id):
            raise _unreadable()
        if not any("jobs show" in item["cmd"] for item in result["next"]):
            result["next"].insert(0, {"cmd": f"mediapilot desk jobs show {job_id}", "why": "查看进度"})
    result["ok"] = True
    return 0, result


def main(argv=None, *, port=8765):
    try:
        _ensure_studio(port)
        status, body = _run(port, list(sys.argv[1:] if argv is None else argv))
        code, result = _result(status, body, port)
    except DeskError as exc:
        code, result = _result(exc.status, {"ok": False, "error": {"code": exc.code, "say": str(exc)}}, port)
    except (OSError, HTTPException):
        code, result = _result(503, {"error": {"code": "studio_unavailable"}}, port)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, SchemaError):
        code, result = _result(502, {"error": {"code": "invalid_response"}}, port)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
