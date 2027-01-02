"""Loopback-only mediapilot-desk client. Studio owns all execution and decisions."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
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


DEFAULT_REQUEST_TIMEOUT = 10
FOOTAGE_OPEN_TIMEOUT_SECONDS = 30 * 60
FOOTAGE_OPEN_NOTICE_SECONDS = 3
FOOTAGE_OPEN_NOTICE = "正在核对原片，大文件第一次要几分钟"

_ERROR_ABS_PATH_RE = re.compile(
    r"(?:/(?:Users|Volumes|private|tmp|var|home|etc|opt|mnt|root|Library|System|Applications|usr|bin|sbin|dev)(?:/|$)"
    r"|(?:^|[\s\"'‘’“”（）()\[\]{},;，；:：])/(?!api/|media/|covers?/|samples?/|previews?/)[^\s/]+/[^\s]*"
    r"|(?<![A-Za-z0-9])[A-Za-z]:(?:\\|/(?!/))"
    r"|\\\\[^\s\\]+\\)"
)


def _safe_error_message(message, fallback):
    if not isinstance(message, str) or not message:
        return fallback
    if message.startswith(("/", "\\")) or _ERROR_ABS_PATH_RE.search(message):
        return fallback
    return message


def _request(port, path, *, body=None, headers=None, timeout=DEFAULT_REQUEST_TIMEOUT):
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


def _request_with_notice(
    port,
    path,
    *,
    body=None,
    headers=None,
    timeout=FOOTAGE_OPEN_TIMEOUT_SECONDS,
    notice_after=FOOTAGE_OPEN_NOTICE_SECONDS,
    notice=FOOTAGE_OPEN_NOTICE,
):
    done = threading.Event()

    def _emit():
        if not done.wait(notice_after) and not done.is_set():
            try:
                sys.stderr.write(notice + "\n")
                sys.stderr.flush()
            except OSError:
                pass

    watcher = threading.Thread(target=_emit, daemon=True)
    watcher.start()
    try:
        return _request(port, path, headers=headers, body=body, timeout=timeout)
    finally:
        done.set()
        watcher.join(timeout=0.5)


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
              "direct", "music", "clips", "assets", "inbox", "jobs", "agent", "asks",
              "tags", "topics"}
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


def _check_output(value, token, *, allow_path_field=False, _allow_data_path=False) -> bool:
    """Reject secrets, redact objects in place and flag paths for the nearest named field."""
    if isinstance(value, dict):
        omitted = []
        for name, item in value.items():
            if (name in {"csrfToken", "agentToken", "cookie", "ticket"}
                    or token in name or "/_studio/session#" in name):
                raise _unreadable()
            if allow_path_field and name == "path" and isinstance(item, str):
                if token in item or "/_studio/session#" in item:
                    raise _unreadable()
                continue
            child_allow = _allow_data_path and name == "data"
            if _check_output(item, token, allow_path_field=child_allow):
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


def _detect_identity(env=None):
    source = os.environ if env is None else env
    if source.get("CLAUDECODE"):
        return "claude-code"
    if source.get("CODEX_THREAD_ID"):
        return "codex"
    return "mediapilot-desk"


def _run_op(port, argv):
    if not argv:
        status, body = _request(port, "/_studio/open", headers={"Origin": f"http://127.0.0.1:{port}"})
        return None, status, body
    identity = _detect_identity()
    token = agent_token(_state(), identity)
    headers = {"Authorization": "Bearer " + token, "X-Desk-Agent": identity}
    status, catalog = _request(port, CATALOG_PATH, headers=headers)
    if status != 200:
        _check_output(catalog, token)
        return None, status, catalog
    help_data = help_json(catalog)
    if argv in (["help"], ["help", "--json"], ["--help"]):
        _check_output(help_data, token)
        return None, 200, {"ok": True, "data": help_data}
    args = [a for a in argv if a != "--json"]
    matches = [c for c in help_data["commands"] if args[:len(c["command"].split())] == c["command"].split()]
    if len(matches) != 1:
        raise _invalid()
    spec = matches[0]
    op = spec["op"]
    value, key = _parse(spec, args[len(spec["command"].split()):])
    status, bootstrap = _request(port, "/api/bootstrap")
    if status != 200:
        _check_output(bootstrap, token)
        return None, status, bootstrap
    if bootstrap.get("ok") is not True or not bootstrap.get("csrfToken"):
        raise _unreadable()
    headers.update({"Content-Type": "application/json", "X-Content-OS-CSRF": bootstrap["csrfToken"],
                    "Idempotency-Key": key})
    path = RUN_PATH.format(op=op)
    is_footage_open = op == "footage.open"
    try:
        if is_footage_open:
            status, body = _request_with_notice(port, path, headers=headers, body=value)
        else:
            status, body = _request(port, path, headers=headers, body=value)
        if not body or ("ok" in body and type(body["ok"]) is not bool):
            raise _unreadable()
        _check_output(body, token, _allow_data_path=is_footage_open)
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
    return op, status, body


def _run(port, argv):
    _op, status, body = _run_op(port, argv)
    return status, body


def _result(status, body, port, *, allow_error_message=False):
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
        elif code == "folder_denied":
            exit_code, say = 3, "有个文件夹不让读，请在这台电脑的系统设置里允许制作台读取。"
        elif code == "outside_allowed":
            exit_code, say = 3, "文件不在允许读取的目录里。"
        elif status in {401, 403} or code in {"unauthenticated", "forbidden", "denied", "revoked"}:
            exit_code, say = 3, "没有这项权限，请检查授权。"
        elif status in {400, 404, 422}:
            exit_code, say = 2, "请检查命令和填写的内容。"
        else:
            exit_code, say = 5, "工作台暂时无法处理，请稍后再试。"
            retry = "later"
        if allow_error_message:
            chosen_say = _safe_error_message(error.get("say") or error.get("message"), say)
        else:
            chosen_say = error.get("say", say)
        result["error"] = dict(code=code, say=chosen_say, retry=retry)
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
        args = list(sys.argv[1:] if argv is None else argv)
        if args[:1] == ["people"]:
            from studio.desk.people.commands import run
            op = "people"
            status, body = run(_state(), args[1:])
        else:
            _ensure_studio(port)
            op, status, body = _run_op(port, args)
        code, result = _result(status, body, port, allow_error_message=(op == "footage.open"))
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
