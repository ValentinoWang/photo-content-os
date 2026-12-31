#!/usr/bin/env python3
"""Capture an NFD-compatible screenshot package for Photo Content OS Studio.

Uses only synthetic demo data created in temporary directories and connects to a
real local Studio server on an ephemeral port (unless --port is specified).
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from http.server import BaseHTTPRequestHandler
    from playwright.sync_api import Page
    from scripts.json_types import JsonRecord, JsonValue
    from typing import TypedDict

    class PageRecord(TypedDict):
        id: str
        uuid: str
        title: str
        role: str
        galleryRole: str
        route: str
        requestedRoute: str
        actualRoute: str
        kind: str
        group: str
        isPrimaryEntry: bool
        file: str
        viewport: dict[str, int]
        deviceScaleFactor: float
        scrollHeight: int
        cssHeight: int
        capturedAt: str
        parts: list[JsonRecord]


    class CapturedPage(TypedDict):
        id: str
        scroll_height: int
        actual_route: str
        captured_at: str
        tiles: list[JsonRecord]


    class CaptureSet(TypedDict):
        captures: list[CapturedPage]
        transitions: list[JsonRecord]


    class CaptureSummary(TypedDict):
        out_dir: str
        pages: list[JsonRecord]
        step_count: int
        verified_count: int

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

from atomic_write import atomic_write_bytes, atomic_write_text, write_json_atomic, write_text_atomic
import argparse
from contextlib import closing
import hashlib
from http.client import HTTPConnection, HTTPException
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPT_DIR.parent
for _path in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from studio.project_store import ProjectStore  # noqa: E402

if __package__ and "." in __package__:
    from ..constants import (
        VIEWPORT_WIDTH,
        VIEWPORT_HEIGHT,
        DEVICE_SCALE_FACTOR,
        ROLE_ID,
        ROLE_TITLE,
        ROLE_COLOR,
        ROLE_VIEWPORT,
        UUID_NAMESPACE,
        DEMO_PROJECT_NAME,
        DEMO_PROJECT_PLATFORM,
        SERVER_READY_RE,
        SERVER_START_TIMEOUT_SEC,
        CAPTURE_TIMEOUT_SEC,
        STUDIO_DENIED_TEXT,
        STUDIO_NO_SESSION_MESSAGE,
        NAV_ORDER,
        GALLERY_NAV_TARGETS,
        STUDIO_VIEW_READY_JS,
        NODE_CAPTURE_DRIVER,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        VIEWPORT_WIDTH,
        VIEWPORT_HEIGHT,
        DEVICE_SCALE_FACTOR,
        ROLE_ID,
        ROLE_TITLE,
        ROLE_COLOR,
        ROLE_VIEWPORT,
        UUID_NAMESPACE,
        DEMO_PROJECT_NAME,
        DEMO_PROJECT_PLATFORM,
        SERVER_READY_RE,
        SERVER_START_TIMEOUT_SEC,
        CAPTURE_TIMEOUT_SEC,
        STUDIO_DENIED_TEXT,
        STUDIO_NO_SESSION_MESSAGE,
        NAV_ORDER,
        GALLERY_NAV_TARGETS,
        STUDIO_VIEW_READY_JS,
        NODE_CAPTURE_DRIVER,
    )


if __package__ and "." in __package__:
    from ..constants import PAGE_SPECS, PAGE_SPECS_BY_ID, PageSpec
else:
    from constants import PAGE_SPECS, PAGE_SPECS_BY_ID, PageSpec


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def stable_uuid(page_id: str) -> str:
    """Return a deterministic RFC 4122 UUID for a stable page identifier."""
    return str(uuid.uuid5(UUID_NAMESPACE, page_id))


def parse_studio_ready_url(line: str) -> str | None:
    """Extract the bound loopback URL printed by launch_studio.py."""
    match = SERVER_READY_RE.search(line)
    if not match:
        return None
    return match.group(1).rstrip("/")


def compute_scroll_segments(total_height: int, viewport_height: int) -> list[dict[str, int]]:
    """Plan non-overlapping vertical scroll offsets covering [0, total_height)."""
    if viewport_height <= 0:
        raise ValueError("viewport_height must be positive")
    effective_total = max(int(total_height), int(viewport_height))
    segments: list[dict[str, int]] = []
    offset = 0
    while offset < effective_total:
        height = min(viewport_height, effective_total - offset)
        segments.append({"offset": offset, "height": height})
        offset += height
    return segments


def stitch_vertical_tiles(
    tiles: Sequence[JsonRecord],
    *,
    width: int,
    total_height: int,
) -> bytes:
    """Stitch segmented viewport captures into one full-page PNG without gaps or overlap.

    Each tile must contain:
      - ``png_bytes``: raw PNG bytes of a single viewport capture
      - ``source_y``: vertical start pixel inside that viewport capture
      - ``height``: vertical height to copy from that capture
      - ``dest_y``: target vertical coordinate in the stitched image
    """
    if width <= 0 or total_height <= 0:
        raise ValueError("width and total_height must be positive")
    if not tiles:
        raise ValueError("at least one tile is required")

    ordered = sorted(tiles, key=lambda item: int(item["dest_y"]))
    canvas = Image.new("RGBA", (int(width), int(total_height)))
    cursor = 0
    for index, tile in enumerate(ordered):
        dest_y = int(tile["dest_y"])
        source_y = int(tile["source_y"])
        slice_height = int(tile["height"])
        if dest_y != cursor:
            raise ValueError(
                f"tile {index} has gap or overlap: expected dest_y={cursor}, got {dest_y}"
            )
        if source_y < 0 or slice_height <= 0:
            raise ValueError(f"tile {index} has invalid source_y={source_y} or height={slice_height}")
        with Image.open(io.BytesIO(tile["png_bytes"])) as img:
            if img.width != width:
                raise ValueError(f"tile {index} width mismatch: expected {width}, got {img.width}")
            if source_y + slice_height > img.height:
                raise ValueError(
                    f"tile {index} slice [{source_y}, {source_y + slice_height}) exceeds tile height {img.height}"
                )
            cropped = img.crop((0, source_y, width, source_y + slice_height)).convert("RGBA")
            canvas.paste(cropped, (0, dest_y))
        cursor += slice_height

    if cursor != total_height:
        raise ValueError(f"stitched height {cursor} does not match total_height {total_height}")

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


def build_manifest_record(
    spec: PageSpec,
    *,
    relative_file: str,
    width: int,
    height: int,
    scroll_height: int,
    sha256_hex: str,
    captured_at: str,
    viewport_width: int = VIEWPORT_WIDTH,
    viewport_height: int = VIEWPORT_HEIGHT,
    actual_route: str | None = None,
) -> PageRecord:
    """Build one manifest record matching NFD screenshot-package.md and gallery_graph.py."""
    if height != scroll_height:
        raise ValueError(
            f"{spec.id}: stitched height ({height}) does not match scrollHeight ({scroll_height})"
        )
    route_value = spec.route
    actual_value = actual_route or route_value
    return {
        "id": spec.id,
        "uuid": stable_uuid(spec.id),
        "title": spec.title,
        "role": ROLE_ID,
        "galleryRole": ROLE_ID,
        "route": route_value,
        "requestedRoute": route_value,
        "actualRoute": actual_value,
        "kind": spec.kind,
        "group": spec.group_id,
        "isPrimaryEntry": spec.is_primary_entry,
        "file": relative_file,
        "viewport": {"width": int(viewport_width), "height": int(viewport_height)},
        "deviceScaleFactor": DEVICE_SCALE_FACTOR,
        "scrollHeight": int(scroll_height),
        "cssHeight": int(height),
        "capturedAt": captured_at,
        "parts": [
            {
                "file": relative_file,
                "width": int(width),
                "height": int(height),
                "sha256": sha256_hex,
            }
        ],
    }


def build_groups(records: Sequence[PageRecord]) -> dict[str, list[JsonRecord]]:
    """Group captured page IDs by sidebar navigation order, with home always first."""
    record_ids = {str(item["id"]) for item in records}
    by_group: dict[str, list[PageSpec]] = {}
    for spec in PAGE_SPECS:
        if spec.id in record_ids:
            by_group.setdefault(spec.group_id, []).append(spec)

    ordered_groups: list[dict[str, Any]] = []
    for _nav_key, group_id, group_title in NAV_ORDER:
        specs = by_group.get(group_id)
        if not specs:
            continue
        sorted_specs = sorted(specs, key=lambda s: (not s.is_primary_entry, PAGE_SPECS.index(s)))
        ordered_groups.append(
            {
                "id": group_id,
                "title": group_title,
                "ids": [spec.id for spec in sorted_specs],
            }
        )
    return {ROLE_ID: ordered_groups}


def build_pages_map(records: Sequence[PageRecord]) -> dict[str, JsonRecord]:
    """Build manifest['pages'] mapping id -> {kind, path}."""
    pages: dict[str, dict[str, Any]] = {}
    for record in records:
        ident = str(record["id"])
        spec = PAGE_SPECS_BY_ID[ident]
        path = [spec.group_title] if spec.group_title == spec.title else [spec.group_title, spec.title]
        pages[ident] = {"kind": spec.kind, "path": path}
    return pages


def build_manifest(
    records: Sequence[PageRecord],
    *,
    generated_at: str,
    source_commit: str,
) -> JsonRecord:
    """Assemble the complete NFD manifest.json payload."""
    groups = build_groups(records)
    pages = build_pages_map(records)
    return {
        "schemaVersion": 3,
        "package": {
            "version": 1,
            "generatedAt": generated_at,
            "sourceCommit": source_commit,
        },
        "roles": [
            {
                "id": ROLE_ID,
                "title": ROLE_TITLE,
                "color": ROLE_COLOR,
                "viewport": ROLE_VIEWPORT,
            }
        ],
        "groups": groups,
        "pages": pages,
        "records": list(records),
        "unreadable": [],
    }


def build_steps_payload(
    transitions: Sequence[JsonRecord],
    *,
    generated_at: str,
) -> JsonRecord:
    """Build steps.json with registered navigation steps and click-verified entries."""
    steps: list[dict[str, Any]] = []
    verified: list[dict[str, Any]] = []
    for order, item in enumerate(transitions):
        kind = str(item.get("kind", "step"))
        if kind not in ("step", "back"):
            raise ValueError(f"unsupported step kind: {kind}")
        from_id = str(item["from"])
        to_id = str(item["to"])
        control = str(item["control"])
        one_way = bool(item.get("oneWay", False))
        steps.append(
            {
                "from": from_id,
                "to": to_id,
                "control": control,
                "kind": kind,
                "oneWay": one_way,
                "order": order,
            }
        )
        ok = bool(item.get("ok", True))
        verified.append(
            {
                "from": from_id,
                "to": to_id,
                "control": control,
                "kind": kind,
                "ok": ok,
                "verifiedAt": str(item.get("verifiedAt") or generated_at),
            }
        )
    return {
        "version": 1,
        "generatedAt": generated_at,
        "steps": steps,
        "verified": verified,
    }


def git_head_commit(repo_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        commit = result.stdout.strip()
        if re.fullmatch(r"[0-9a-f]{40}", commit):
            return commit
    except (OSError, subprocess.SubprocessError):
        pass
    return "unreadable"


def parse_demo_project_output(stdout: str) -> JsonRecord:
    """Extract the trailing JSON object printed by create_demo_project.py."""
    decoder = json.JSONDecoder()
    for index in range(len(stdout) - 1, -1, -1):
        if stdout[index] != "{":
            continue
        try:
            value, end = decoder.raw_decode(stdout, index)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and not stdout[end:].strip():
            return value
    raise ValueError(f"tooling/create_demo_project.py did not emit a trailing JSON object: {stdout[-200:]!r}")


def prepare_demo_environment(tmp_root: Path) -> tuple[Path, Path, JsonRecord]:
    """Create a synthetic demo project and register it inside an isolated Studio state dir."""
    media_root = tmp_root / "media-root"
    state_dir = tmp_root / "studio-state"
    media_root.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        str(SCRIPT_DIR / "tooling/create_demo_project.py"),
        "--workspace-root",
        str(media_root),
        "--project-name",
        DEMO_PROJECT_NAME,
    ]
    env = {**os.environ, "LOCAL_MEDIA_ROOT": str(media_root)}
    proc = subprocess.run(cmd, env=env, check=True, capture_output=True, text=True, timeout=60)
    demo_result = parse_demo_project_output(proc.stdout)
    project_dir = Path(str(demo_result["project_dir"]))

    store = ProjectStore(state_dir)
    project = store.create_project(
        title=DEMO_PROJECT_NAME,
        platform=DEMO_PROJECT_PLATFORM,
        local_workspace=str(project_dir),
    )
    return media_root, state_dir, project


_SESSION_LINK_RE = re.compile(r"/_studio/session#[^\s\"'`)]*")


def _redact_session(text: str, session_link: str = "") -> str:
    """Remove one-time session URLs and tickets from logs or error messages."""
    redacted = _SESSION_LINK_RE.sub("/_studio/session#[redacted]", text)
    if session_link:
        redacted = redacted.replace(session_link, "[redacted]")
        if "#" in session_link:
            ticket = session_link.split("#", 1)[1].strip()
            if ticket:
                redacted = redacted.replace(ticket, "[redacted]")
    return redacted


def _validate_session_link(base_url: str, session_link: str | None) -> str:
    prefix = base_url.rstrip("/") + "/_studio/session#"
    if not isinstance(session_link, str):
        raise RuntimeError(STUDIO_NO_SESSION_MESSAGE)
    cleaned = session_link.strip()
    if not cleaned.startswith(prefix) or not cleaned[len(prefix):].strip():
        raise RuntimeError(STUDIO_NO_SESSION_MESSAGE)
    return cleaned


def _read_and_remove_session_link(session_file: Path | None, base_url: str) -> str:
    """Read a one-time session link from a private temp file and remove it immediately."""
    if session_file is None:
        raise RuntimeError(STUDIO_NO_SESSION_MESSAGE)
    try:
        try:
            info = session_file.lstat()
        except FileNotFoundError:
            raise RuntimeError(STUDIO_NO_SESSION_MESSAGE) from None
        if not stat.S_ISREG(info.st_mode) or (sys.platform != "win32" and stat.S_IMODE(info.st_mode) != 0o600):
            raise RuntimeError(STUDIO_NO_SESSION_MESSAGE)
        raw = session_file.read_text(encoding="utf-8")
    except OSError:
        raise RuntimeError(STUDIO_NO_SESSION_MESSAGE) from None
    finally:
        session_file.unlink(missing_ok=True)
    return _validate_session_link(base_url, raw)


def _request_reopen_session_link(base_url: str) -> str:
    """Request a session link through Studio's existing reopen endpoint, or fail closed."""
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.port is None
        or parsed.username is not None
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError(STUDIO_NO_SESSION_MESSAGE)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    try:
        with closing(HTTPConnection(parsed.hostname, parsed.port, timeout=5)) as conn:
            conn.request("POST", "/_studio/open", headers={"Host": parsed.netloc, "Origin": origin})
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="ignore").strip()
    except (OSError, HTTPException):
        raise RuntimeError(STUDIO_NO_SESSION_MESSAGE) from None
    if resp.status not in (200, 201, 204):
        raise RuntimeError(STUDIO_NO_SESSION_MESSAGE)
    if body:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            candidate = body
        else:
            candidate = (
                payload.get("url") or payload.get("link") or payload.get("sessionUrl") or ""
                if isinstance(payload, dict)
                else ""
            )
        if isinstance(candidate, str) and candidate.strip():
            return _validate_session_link(origin, candidate.strip())
    raise RuntimeError(STUDIO_NO_SESSION_MESSAGE)


def _empty_demo_data_from_schema(schema: Mapping[str, JsonValue] | None) -> JsonRecord:
    """Build an empty 200 payload solely from a registered op's 200 data schema."""
    if not isinstance(schema, Mapping):
        return {}
    props = schema.get("properties")
    data_schema = props.get("data") if isinstance(props, Mapping) else None
    if not isinstance(data_schema, Mapping):
        return {}
    data_props = data_schema.get("properties")
    if not isinstance(data_props, Mapping):
        data_props = {}
    defaults: dict[str, Any] = {
        "scanId": "",
        "planId": "",
        "revision": 0,
        "cutMode": "trash",
        "naming": {"state": "none", "doneFrames": 0, "totalFrames": 0},
        "counts": {"total": 0, "ask": 0, "put": 0, "cut": 0},
        "lanes": {"ask": "todo", "put": "todo", "cut": "todo"},
        "questions": [],
        "albums": [],
        "cutItems": [],
        "cleanBox": {},
        "goneItems": [],
    }
    payload: dict[str, Any] = {}
    for key in data_schema.get("required") or ():
        if key in defaults:
            payload[key] = defaults[key]
            continue
        spec = data_props.get(key) if isinstance(data_props.get(key), Mapping) else {}
        typ = spec.get("type")
        if typ == "array" or (isinstance(typ, list) and "array" in typ):
            payload[key] = []
        elif typ == "object" or (isinstance(typ, list) and "object" in typ):
            payload[key] = {}
        elif typ == "integer" or (isinstance(typ, list) and "integer" in typ):
            payload[key] = 0
        elif typ == "boolean" or (isinstance(typ, list) and "boolean" in typ):
            payload[key] = False
        else:
            payload[key] = ""
    return payload


def _demo_startup_handler(base_cls: type[BaseHTTPRequestHandler], registry: Registry) -> type[BaseHTTPRequestHandler]:
    """Return empty 200 shapes for registered read-only startup ops that have no demo batch yet."""
    from studio.desk.runtime import _READ_ONLY_NO_RECEIPT

    catalog = registry.catalog() if hasattr(registry, "catalog") else {}
    read_only_schemas: dict[str, Any] = {}
    for entry in catalog.get("operations") or ():
        op = entry.get("op")
        if op in _READ_ONLY_NO_RECEIPT:
            responses = entry.get("responses")
            read_only_schemas[op] = responses.get("200") if isinstance(responses, Mapping) else None

    class DemoStartupHandler(base_cls):
        def _json(self, status: int, value: JsonValue) -> None:
            raw_path = getattr(self, "path", "").split("?", 1)[0]
            if (
                int(status) == 404
                and raw_path.startswith("/api/desk/run/")
                and isinstance(value, Mapping)
                and isinstance(value.get("error"), Mapping)
                and value["error"].get("code") == "batch_missing"
            ):
                op = raw_path[len("/api/desk/run/"):]
                if op in read_only_schemas:
                    empty = _empty_demo_data_from_schema(read_only_schemas[op])
                    super()._json(200, {"ok": True, "data": empty})
                    return
            super()._json(status, value)

    return DemoStartupHandler


def _real_desk_registry() -> Registry:
    """Build the real Desk operation registry without altering studio.server.serve."""
    from studio.desk.bootstrap import _install
    from studio.desk.registry import Registry

    registry = Registry()
    _install(registry)
    return registry


def _serve_demo(state_dir: Path, port: int, session_file: Path | None = None) -> None:
    """Run the real Studio on loopback for the isolated demo."""
    from launch_studio import _session_handler
    from studio.server import serve

    ready_url: list[str] = []
    with serve(
        state_dir=state_dir,
        port=port,
        prepare_caches=True,
        on_ready=ready_url.append,
    ) as server:
        if hasattr(server, "RequestHandlerClass"):
            server.RequestHandlerClass = _demo_startup_handler(
                server.RequestHandlerClass, _real_desk_registry()
            )
        sessions = getattr(server, "desk_sessions", None)
        if sessions is not None:
            server.RequestHandlerClass = _session_handler(server.RequestHandlerClass, sessions)
            if session_file is not None:
                write_text_atomic(
                    session_file,
                    sessions.link,
                    mode=None if sys.platform == "win32" else 0o600,
                    random_temp=True,
                    cleanup="always",
                    fsync=True,
                )
        elif session_file is not None:
            raise RuntimeError(STUDIO_NO_SESSION_MESSAGE)
        if ready_url:
            print(f"Photo Content OS Studio: {ready_url[0]}", flush=True)
        server.serve_forever()


def start_studio_server(
    *,
    state_dir: Path,
    media_root: Path,
    port: int,
    session_file: Path | None = None,
) -> tuple[subprocess.Popen[str], str]:
    """Start the isolated demo Studio on the requested (or ephemeral) port and read back its URL."""
    env = {
        **os.environ,
        "LOCAL_MEDIA_ROOT": str(media_root),
        "PYTHONUNBUFFERED": "1",
    }
    cmd = [
        sys.executable,
        "-c",
        "from qa.capture_nfd_gallery import _serve_demo; "
        "from pathlib import Path; import sys; "
        "_serve_demo(Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)",
        str(state_dir),
        str(port),
    ]
    if session_file is not None:
        cmd.append(str(session_file))
    proc = subprocess.Popen(
        cmd,
        cwd=SCRIPT_DIR,
        env=env,
        stdout=subprocess.PIPE,
        # HTTP access logs must not fill the readiness pipe after we stop reading it.
        text=True,
        start_new_session=True,
    )
    assert proc.stdout is not None
    deadline = time.monotonic() + SERVER_START_TIMEOUT_SEC
    output_lines: list[str] = []
    try:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                rest = proc.stdout.read()
                if rest:
                    output_lines.append(rest)
                raise RuntimeError(
                    f"Studio exited before ready (rc={proc.returncode}): "
                    f"{_redact_session(''.join(output_lines).strip())}"
                )
            line = proc.stdout.readline()
            if not line:
                time.sleep(0.05)
                continue
            output_lines.append(line)
            url = parse_studio_ready_url(line)
            if url:
                return proc, url
        raise TimeoutError(
            f"Timed out waiting for Studio ready URL after {SERVER_START_TIMEOUT_SEC}s: "
            f"{_redact_session(''.join(output_lines).strip())}"
        )
    except Exception:
        stop_process(proc)
        raise


def stop_process(proc: subprocess.Popen[str] | subprocess.Popen[bytes] | None) -> None:
    """Terminate a spawned process group cleanly, escalating to SIGKILL if needed."""
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            proc.terminate()
    except ProcessLookupError:
        return
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _resolve_browser_executable() -> str | None:
    env_browser = os.environ.get("VIDEO_RENDER_BROWSER", "").strip()
    if env_browser and Path(env_browser).is_file():
        return env_browser
    for base in _tool_search_roots():
        for rel in (
            ".tools/browsers/chromium_headless_shell-1228/chrome-headless-shell-linux64/chrome-headless-shell",
            ".tools/browsers/chromium-1228/chrome-linux64/chrome",
        ):
            candidate = base / rel
            if candidate.is_file():
                return str(candidate)
    return None


def _tool_search_roots() -> list[Path]:
    roots: list[Path] = [REPO_ROOT]
    venv_path = REPO_ROOT / ".venv"
    if venv_path.is_symlink():
        resolved_parent = venv_path.resolve().parent
        if resolved_parent not in roots:
            roots.append(resolved_parent)
    return roots


def _resolve_node_and_playwright() -> tuple[str, str]:
    node_bin = shutil.which("node")
    if not node_bin:
        for base in _tool_search_roots():
            candidate = base / ".tools/node/bin/node"
            if candidate.is_file():
                node_bin = str(candidate)
                break
    if not node_bin:
        raise RuntimeError("Node.js binary not found for Playwright capture fallback")

    candidates: list[str] = []
    for env_name in ("PLAYWRIGHT_MODULE", "VIDEO_RENDER_PLAYWRIGHT_MODULE"):
        value = os.environ.get(env_name, "").strip()
        if value:
            candidates.append(value)
    for base in _tool_search_roots():
        candidates.append(str(base / ".tools/browser-runtime/node_modules/playwright/index.mjs"))
        candidates.append(str(base / ".tools/browser-runtime/node_modules/playwright/index.js"))

    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            if path.name == "index.js" and path.with_name("index.mjs").is_file():
                return node_bin, str(path.with_name("index.mjs"))
            return node_bin, str(path)

    raise RuntimeError(
        "Neither Python playwright.sync_api nor Node.js Playwright module could be located"
    )


def _capture_via_python_playwright(
    base_url: str,
    raw_dir: Path,
    *,
    browser_executable: str | None,
    session_link: str,
) -> CaptureSet:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

    session_link = _validate_session_link(base_url, session_link)
    raw_dir.mkdir(parents=True, exist_ok=True)
    captures: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []

    def wait_view_ready(page: Page, expected_state_prefix: str, required_selector: str) -> None:
        args = [expected_state_prefix, required_selector, False]
        try:
            page.wait_for_function(STUDIO_VIEW_READY_JS, arg=args, timeout=15000)
            page.wait_for_load_state("networkidle", timeout=15000)
            page.evaluate("() => document.fonts.ready")
            page.wait_for_timeout(150)
            page.wait_for_function(STUDIO_VIEW_READY_JS, arg=args, timeout=15000)
        except PlaywrightTimeoutError:
            page.evaluate(STUDIO_VIEW_READY_JS, [*args, True])
            raise

    def capture_segmented(page: Page, page_id: str) -> CapturedPage:
        page.evaluate("() => window.scrollTo(0, 0)")
        page.wait_for_timeout(80)
        total_height = int(
            page.evaluate(
                """() => {
                  const el = document.scrollingElement || document.documentElement;
                  return Math.max(window.innerHeight, el.scrollHeight, document.body.scrollHeight);
                }"""
            )
        )
        segments = compute_scroll_segments(total_height, VIEWPORT_HEIGHT)
        tile_meta: list[dict[str, Any]] = []
        for idx, segment in enumerate(segments):
            offset = segment["offset"]
            slice_height = segment["height"]
            actual_y = int(
                page.evaluate(
                    """(y) => { window.scrollTo(0, y); return Math.round(window.scrollY); }""",
                    offset,
                )
            )
            page.wait_for_timeout(100)
            source_y = offset - actual_y
            if source_y < 0 or source_y + slice_height > VIEWPORT_HEIGHT:
                raise RuntimeError(
                    f"{page_id}: uncovered scroll segment offset={offset}, actual_y={actual_y}, slice_height={slice_height}"
                )
            tile_path = raw_dir / f"{page_id}-tile-{idx}.png"
            page.screenshot(path=str(tile_path), full_page=False, animations="disabled")
            tile_meta.append(
                {
                    "file": str(tile_path),
                    "source_y": source_y,
                    "height": slice_height,
                    "dest_y": offset,
                }
            )
        page.evaluate("() => window.scrollTo(0, 0)")
        actual_hash = str(page.evaluate("() => '/' + (location.hash || '')"))
        return {
            "id": page_id,
            "scroll_height": total_height,
            "actual_route": actual_hash,
            "captured_at": utc_now_iso(),
            "tiles": tile_meta,
        }

    launch_kwargs: dict[str, Any] = {"headless": True}
    if browser_executable:
        launch_kwargs["executable_path"] = browser_executable

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**launch_kwargs)
        try:
            context = browser.new_context(
                viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
                device_scale_factor=DEVICE_SCALE_FACTOR,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
            )
            page = context.new_page()
            page.on("pageerror", lambda err: page_errors.append(_redact_session(str(err), session_link)))
            page.on(
                "response",
                lambda resp: failed_requests.append(_redact_session(f"{resp.status} {resp.url}", session_link))
                if resp.status >= 400 and resp.url.startswith(base_url)
                else None,
            )

            page.goto(session_link, wait_until="commit", timeout=20000)
            page.wait_for_url(base_url.rstrip("/") + "/", timeout=20000)
            page.wait_for_load_state("networkidle", timeout=20000)
            if failed_requests:
                raise RuntimeError(
                    f"HTTP errors during session bootstrap: {'; '.join(failed_requests)}"
                )
            initial_body = str(page.evaluate("() => document.body?.innerText || ''"))
            if STUDIO_DENIED_TEXT in initial_body:
                raise RuntimeError(f"Studio rendered error state: {STUDIO_DENIED_TEXT}")
            wait_view_ready(page, "home", '[data-design-id="R208-HOME-recent"] [data-piece]')
            captures.append(capture_segmented(page, "studio-home"))

            for from_id, to_id, nav_key, control, state_prefix, selector in GALLERY_NAV_TARGETS:
                page.locator(f'.nav [data-nav="{nav_key}"]').click()
                wait_view_ready(page, state_prefix, selector)
                transitions.append(
                    {
                        "from": from_id,
                        "to": to_id,
                        "control": control,
                        "kind": "step",
                        "oneWay": False,
                        "ok": True,
                        "verifiedAt": utc_now_iso(),
                    }
                )
                captures.append(capture_segmented(page, to_id))

            # Return to home and click into the demo project detail
            page.locator('.nav [data-nav="home"]').click()
            wait_view_ready(page, "home", '[data-design-id="R208-HOME-recent"] [data-piece]')
            transitions.append(
                {
                    "from": "studio-settings",
                    "to": "studio-home",
                    "control": "工作台",
                    "kind": "step",
                    "oneWay": False,
                    "ok": True,
                    "verifiedAt": utc_now_iso(),
                }
            )

            piece_card = page.locator(
                ':is(#desk-page [data-design-id="home-next"] button[data-project-id],'
                ' #desk-page .work[data-project-id],'
                ' [data-design-id="R208-HOME-recent"] [data-piece]):visible'
            ).first
            title_el = piece_card.locator("b, .ty-row-title").first
            raw_title = title_el.text_content() if title_el.count() else piece_card.text_content()
            piece_title = (raw_title or "").strip() or "演示作品"
            piece_card.click()
            wait_view_ready(page, "piece-", '[data-design-id="R208-STEPS"], [data-design-id$="-steps"], .wf-steps')
            transitions.append(
                {
                    "from": "studio-home",
                    "to": "studio-project-detail",
                    "control": piece_title,
                    "kind": "step",
                    "oneWay": False,
                    "ok": True,
                    "verifiedAt": utc_now_iso(),
                }
            )
            captures.append(capture_segmented(page, "studio-project-detail"))

            # Verify breadcrumb back to projects
            page.locator(':is(#crumb, .wf-crumb, .crumb) button[data-go="projects"]:visible').click()
            wait_view_ready(page, "projects", '[data-design-id="R208-PROJECTS"]')
            transitions.append(
                {
                    "from": "studio-project-detail",
                    "to": "studio-projects",
                    "control": "项目",
                    "kind": "back",
                    "oneWay": False,
                    "ok": True,
                    "verifiedAt": utc_now_iso(),
                }
            )
            context.close()
        except Exception as exc:
            raise RuntimeError(_redact_session(str(exc), session_link)) from None
        finally:
            browser.close()

    if page_errors:
        raise RuntimeError(f"Page JS errors during capture: {'; '.join(page_errors)}")
    if failed_requests:
        raise RuntimeError(f"HTTP errors during capture: {'; '.join(failed_requests)}")

    return {"captures": captures, "transitions": transitions}




def _capture_via_node_playwright(
    base_url: str,
    raw_dir: Path,
    *,
    browser_executable: str | None,
    session_link: str,
) -> CaptureSet:
    session_link = _validate_session_link(base_url, session_link)
    node_bin, pw_module = _resolve_node_and_playwright()
    driver_path = raw_dir / "capture_driver.mjs"
    result_path = raw_dir / "capture_raw.json"
    raw_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(driver_path, NODE_CAPTURE_DRIVER, encoding="utf-8")

    env = {
        **os.environ,
        "NFD_PW_MODULE": pw_module,
        "NFD_BROWSER_EXE": browser_executable or "",
        "NFD_BASE_URL": base_url,
        "NFD_RAW_DIR": str(raw_dir),
        "NFD_RESULT_PATH": str(result_path),
        "NFD_VIEWPORT_WIDTH": str(VIEWPORT_WIDTH),
        "NFD_VIEWPORT_HEIGHT": str(VIEWPORT_HEIGHT),
    }
    proc = subprocess.Popen(
        [node_bin, str(driver_path)],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(input=session_link, timeout=CAPTURE_TIMEOUT_SEC)
    except Exception:
        stop_process(proc)
        raise
    if proc.returncode != 0:
        raise RuntimeError(
            f"Node Playwright capture failed (rc={proc.returncode}): "
            f"{_redact_session((stderr or stdout).strip(), session_link)}"
        )
    return json.loads(result_path.read_text(encoding="utf-8"))


def run_browser_capture(
    base_url: str,
    raw_dir: Path,
    *,
    session_link: str | None = None,
) -> CaptureSet:
    """Capture Studio views using Python playwright.sync_api, falling back to repo Node Playwright."""
    validated_link = _validate_session_link(base_url, session_link)
    browser_executable = _resolve_browser_executable()
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return _capture_via_node_playwright(
            base_url,
            raw_dir,
            browser_executable=browser_executable,
            session_link=validated_link,
        )
    return _capture_via_python_playwright(
        base_url,
        raw_dir,
        browser_executable=browser_executable,
        session_link=validated_link,
    )


def validate_output_directory(out_dir: Path) -> Path:
    resolved = out_dir.expanduser().resolve()
    parent = resolved.parent
    if not parent.exists() or not parent.is_dir():
        raise FileNotFoundError(f"output parent directory does not exist or is not a directory: {parent}")
    if resolved.exists() and not resolved.is_dir():
        raise NotADirectoryError(f"output path exists and is not a directory: {resolved}")
    return resolved


def write_package_from_raw(
    raw_data: CaptureSet,
    *,
    out_dir: Path,
    source_commit: str,
) -> CaptureSummary:
    """Stitch raw tiles and write screenshots/, manifest.json, and steps.json into out_dir."""
    out_dir.mkdir(parents=False, exist_ok=True)
    screenshots_dir = out_dir / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    for item in raw_data["captures"]:
        page_id = str(item["id"])
        spec = PAGE_SPECS_BY_ID[page_id]
        scroll_height = int(item["scroll_height"])
        tiles_input = [
            {
                "png_bytes": Path(str(tile["file"])).read_bytes(),
                "source_y": int(tile["source_y"]),
                "height": int(tile["height"]),
                "dest_y": int(tile["dest_y"]),
            }
            for tile in item["tiles"]
        ]
        stitched_png = stitch_vertical_tiles(
            tiles_input,
            width=VIEWPORT_WIDTH,
            total_height=scroll_height,
        )
        with Image.open(io.BytesIO(stitched_png)) as stitched_img:
            stitched_width, stitched_height = stitched_img.size

        relative_file = f"screenshots/{page_id}.png"
        dest_file = out_dir / relative_file
        atomic_write_bytes(dest_file, stitched_png)
        sha_hex = hashlib.sha256(stitched_png).hexdigest()

        records.append(
            build_manifest_record(
                spec,
                relative_file=relative_file,
                width=stitched_width,
                height=stitched_height,
                scroll_height=scroll_height,
                sha256_hex=sha_hex,
                captured_at=str(item["captured_at"]),
                actual_route=str(item.get("actual_route") or spec.route),
            )
        )

    generated_at = utc_now_iso()
    manifest = build_manifest(records, generated_at=generated_at, source_commit=source_commit)
    steps_payload = build_steps_payload(raw_data["transitions"], generated_at=generated_at)

    for filename, data in (("manifest.json", manifest), ("steps.json", steps_payload)):
        report = out_dir / filename
        write_json_atomic(report.resolve(), data, mode=report.stat().st_mode if report.exists() else None,
                          create_parent=False, cleanup="error")
    return {
        "out_dir": str(out_dir),
        "pages": [
            {
                "id": record["id"],
                "title": record["title"],
                "route": record["route"],
                "scrollHeight": record["scrollHeight"],
                "stitchedHeight": record["parts"][0]["height"],
                "width": record["parts"][0]["width"],
                "file": record["file"],
            }
            for record in records
        ],
        "step_count": len(steps_payload["steps"]),
        "verified_count": len(steps_payload["verified"]),
    }


def capture_gallery(*, out_dir: Path, port: int = 0) -> CaptureSummary:
    """Run the full isolated demo Studio capture and always clean up temp state and processes."""
    if port < 0 or port > 65535:
        raise ValueError(f"port out of range: {port}")

    tmp_root = Path(tempfile.mkdtemp(prefix="pco-nfd-gallery-"))
    session_file = tmp_root / "studio-session.link"
    server_proc: subprocess.Popen[str] | None = None
    try:
        validated_out = validate_output_directory(out_dir)
        media_root, state_dir, _project = prepare_demo_environment(tmp_root)
        server_proc, base_url = start_studio_server(
            state_dir=state_dir,
            media_root=media_root,
            port=port,
            session_file=session_file,
        )
        session_link = _read_and_remove_session_link(session_file, base_url)
        raw_data = run_browser_capture(
            base_url,
            tmp_root / "raw-captures",
            session_link=session_link,
        )
        summary = write_package_from_raw(
            raw_data,
            out_dir=validated_out,
            source_commit=git_head_commit(REPO_ROOT),
        )
        summary["studio_url"] = base_url
        return summary
    finally:
        session_file.unlink(missing_ok=True)
        stop_process(server_proc)
        shutil.rmtree(tmp_root, ignore_errors=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Capture an NFD-compatible screenshot package for Photo Content OS Studio."
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Destination directory for the screenshot package (parent directory must exist).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Loopback port for isolated Studio server (default: 0 for OS-assigned free port).",
    )
    args = parser.parse_args(argv)
    summary = capture_gallery(out_dir=args.out, port=args.port)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
