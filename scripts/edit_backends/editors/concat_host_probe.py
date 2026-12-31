"""Build, probe and judge embedded Studio chrome inside Concat on macOS."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from atomic_write import write_json_atomic
from edit_backends.constants import FPS
from edit_backends.editors import concat_adapter, concat_build
from edit_backends.editors.concat_mcp import ConcatMCP
from edit_backends.interface import BackendError
from media import file_sha256

EMBED_ROOT = Path.home() / ".photo-content-os/concat-embed"
MODE_FILE = EMBED_ROOT / "mode.json"
PROBE_SWIFT = Path(__file__).with_name("concat_probe.swift")
REQUIRED_CHECKS = ("key", "focus", "ime", "resize")
REQUIRED_CHECK_FIELDS: dict[str, tuple[str, ...]] = {
    "key": ("editorPlayed", "undoRestored", "webSawSpace"),
    "ime": ("webCommitted", "editorCommitted"),
}
REQUIRED_PERMISSIONS = ("accessibility", "screenRecording", "pinyin")
EXIT_CODES = {"embedded": 0, "dual": 3, "untested": 4}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
QUIET_MISSING_DETAILS: dict[str, str] = {
    "quiet:dialog_blocking": "Concat 弹了一个框，没敢替你按",
    "quiet:window_not_seen": "Concat 还开着，没认出它的窗口",
    "quiet:window_not_movable": "系统窗口表看到了 Concat 窗口，但辅助功能拿不到，无法安全移到屏幕外（未显示）",
    "quiet:window_too_small": "Concat 的窗口没展开",
    "quiet:app_crashed": "Concat 进程中途退出",
    "quiet:window_on_screen": "普通桌面上藏不干净，等你开着全屏应用、停手 90 秒时再试",
    "quiet:home_not_isolated": "Concat 没写进隔离目录",
    "quiet:focus_stolen": "Concat 抢了焦点且未在 1 秒内退回",
    "quiet:watchdog_blind": "焦点看门狗读不到前台窗口",
    "quiet:process_list_unreadable": "读不到系统进程表，不敢启动",
    "quiet:owned_pid_not_found": "没找到本次启动的 Concat 进程号",
    "quiet:user_active": "用户刚动过键盘鼠标，未启动",
    "quiet:resize:no_size_tested": "三种窗口尺寸都没测到，放大缩小未完成",
}
QUIET_PLACEMENT_LABELS: dict[str, str] = {
    "other_space": "另一个桌面空间",
    "offscreen": "屏幕外",
    "visible": "当前屏幕可见",
}
_LOCAL_PATH_PATTERNS = (
    re.compile(r"""file://[^\s"'<>()\[\]{},;:]+"""),
    re.compile(r"""(?:(?<=^)|(?<=[\s"'(\[=:,;]))(?:/__HOME__|~)(?:/[^\s"'<>()\[\]{},;:]+)?"""),
    re.compile(
        r"""(?:(?<=^)|(?<=[\s"'(\[=:,;]))/(?!/)(?:Users|private|var|tmp|Applications|Volumes|Library|System|opt|home|root|etc|usr)(?:/[^\s"'<>()\[\]{},;:]+)?"""
    ),
    re.compile(r"""(?:(?<=^)|(?<=[\s"'(\[=:,;]))/(?!/)(?:[^\s"'<>()\[\]{},;:/]+/)+[^\s"'<>()\[\]{},;:/]*"""),
)

_TEST_HTML = """<!doctype html>
<html lang="zh-Hans">
<head>
<meta charset="utf-8">
<style>
  html, body { margin: 0; padding: 0; background: #181a1f; color: #f1f3f5; font-family: -apple-system, sans-serif; }
  .top { position: fixed; top: 0; left: 0; right: 0; height: 56px; display: flex; align-items: center; gap: 12px; padding-left: 72px; background: #20232a; }
  .rail { position: fixed; top: 56px; left: 0; bottom: 0; width: 60px; background: #1c1f26; }
  #studio-btn { position: fixed; left: 80px; top: 14px; width: 40px; height: 28px; padding: 0; border: 0; border-radius: 6px; background: #4c8bf5; color: #fff; }
  #studio-rail-btn { position: fixed; left: 10px; top: 120px; width: 40px; height: 28px; padding: 0; border: 0; border-radius: 6px; background: #4c8bf5; color: #fff; }
  #studio-input { position: fixed; left: 160px; top: 14px; width: 220px; height: 28px; box-sizing: border-box; font-size: 14px; }
  #nav-other { position: fixed; left: 420px; top: 14px; width: 56px; height: 28px; line-height: 28px; text-align: center; background: #3b4252; color: #fff; text-decoration: none; border-radius: 6px; font-size: 12px; }
</style>
</head>
<body>
  <div class="top"></div>
  <div class="rail"></div>
  <button id="studio-btn" type="button">点</button>
  <button id="studio-rail-btn" type="button">侧</button>
  <input id="studio-input" type="text" placeholder="输入测试">
  <a id="nav-other" href="/other">跳转</a>
  <script>
    function post(payload) {
      fetch('/report', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) });
    }
    post({ type: 'page', path: location.pathname });
    document.getElementById('studio-btn').addEventListener('click', (e) => {
      post({ type: 'click', clientX: e.clientX, clientY: e.clientY });
    });
    document.getElementById('studio-rail-btn').addEventListener('click', (e) => {
      post({ type: 'rail_click', clientX: e.clientX, clientY: e.clientY });
    });
    const input = document.getElementById('studio-input');
    input.addEventListener('keydown', (e) => post({ type: 'keydown', key: e.key }));
    input.addEventListener('input', () => post({ type: 'input', value: input.value }));
    input.addEventListener('compositionstart', () => post({ type: 'compositionstart' }));
    input.addEventListener('compositionend', (e) => post({ type: 'compositionend', data: e.data || '' }));
  </script>
</body>
</html>
"""

_OTHER_HTML = """<!doctype html>
<html lang="zh-Hans">
<head>
<meta charset="utf-8">
<style>
  html, body { margin: 0; padding: 0; background: #262936; color: #f1f3f5; font-family: -apple-system, sans-serif; }
  #back-link { position: fixed; left: 420px; top: 14px; width: 56px; height: 28px; line-height: 28px; text-align: center; background: #4c8bf5; color: #fff; text-decoration: none; border-radius: 6px; font-size: 12px; }
</style>
</head>
<body>
  <a id="back-link" href="/">返回</a>
  <script>
    fetch('/report', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ type: 'page', path: location.pathname }) });
  </script>
</body>
</html>
"""


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.match(value))


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _app_binary(app: Path) -> Path:
    return Path(app) / "Contents/MacOS/concat"


def _read_app_digest(app: Path) -> tuple[str, list[str]]:
    binary = _app_binary(app)
    try:
        if binary.is_symlink() or not binary.is_file():
            return "", ["app_binary_missing"]
        return file_sha256(binary), []
    except FileNotFoundError:
        return "", ["app_binary_missing"]
    except OSError:
        return "", ["app_binary_unreadable"]


def probe_embedding(proof: JsonRecord, app_digest: str) -> JsonRecord:
    """Pure verdict function mapping probe proof + app binary digest to mode."""
    if not isinstance(proof, dict):
        return {
            "mode": "untested",
            "exitCode": EXIT_CODES["untested"],
            "buildDigest": app_digest if _is_sha256(app_digest) else None,
            "checks": {name: {"ok": None, "detail": "证据不可读"} for name in REQUIRED_CHECKS},
            "missing": ["proof_unreadable"],
            "failed": [],
            "reason": "没测过：证据不可读",
        }

    missing: list[str] = []
    failed: list[str] = []

    platform = proof.get("platform")
    if platform != "darwin":
        missing.append("platform:macos")

    raw_missing = proof.get("missing")
    if isinstance(raw_missing, list):
        for item in raw_missing:
            if isinstance(item, str) and item.strip():
                missing.append(item.strip())

    permissions = proof.get("permissions")
    if not isinstance(permissions, dict):
        for key in REQUIRED_PERMISSIONS:
            missing.append(f"permission:{key}")
    else:
        for key in REQUIRED_PERMISSIONS:
            if permissions.get(key) is not True:
                missing.append(f"permission:{key}")
        for key, value in permissions.items():
            if key not in REQUIRED_PERMISSIONS and value is not True:
                missing.append(f"permission:{key}")

    valid_app_digest = _is_sha256(app_digest)
    if not valid_app_digest:
        missing.append("app_digest")

    proof_digest = proof.get("appDigest")
    valid_proof_digest = _is_sha256(proof_digest)
    if not valid_proof_digest:
        missing.append("proof_app_digest")
    elif valid_app_digest and proof_digest != app_digest:
        missing.append("digest_mismatch")

    raw_checks = proof.get("checks")
    normalized: dict[str, dict] = {}
    if not isinstance(raw_checks, dict):
        missing.append("checks")
        for name in REQUIRED_CHECKS:
            normalized[name] = {"ok": None, "detail": "缺少检查结果"}
    else:
        for name in REQUIRED_CHECKS:
            entry = raw_checks.get(name)
            if not isinstance(entry, dict):
                missing.append(f"check:{name}")
                normalized[name] = {"ok": None, "detail": "未测"}
                continue
            status = entry.get("status")
            ok = entry.get("ok")
            if status in ("untested", "blocked", "missing", "error") and ok is not False:
                missing.append(f"check:{name}:{status}")
                normalized[name] = {**entry, "ok": None}
            elif name == "resize" and "scales" in entry:
                raw_scales = entry.get("scales")
                valid_scales = (
                    [s for s in raw_scales if isinstance(s, int) and not isinstance(s, bool) and s > 0]
                    if isinstance(raw_scales, list)
                    else []
                )
                if not valid_scales:
                    missing.append("check:resize:no_display_tested")
                    normalized[name] = {**entry, "ok": None}
                elif isinstance(ok, bool):
                    row = dict(entry)
                    skipped = row.get("skipped")
                    if not isinstance(skipped, list):
                        skipped = []
                        if 1 not in valid_scales:
                            skipped.append("1x")
                        if 2 not in valid_scales:
                            skipped.append("2x")
                        row["skipped"] = skipped
                    detail = str(row.get("detail") or "")
                    for label, note in (("1x", "没有 1 倍屏，没测"), ("2x", "没有 2 倍屏，没测")):
                        if label in skipped and note not in detail:
                            detail = f"{detail}；{note}" if detail else note
                    if detail:
                        row["detail"] = detail
                    normalized[name] = row
                    if not ok:
                        failed.append(name)
                else:
                    missing.append(f"check:{name}")
                    normalized[name] = {**entry, "ok": None}
            elif name in REQUIRED_CHECK_FIELDS:
                subfields = REQUIRED_CHECK_FIELDS[name]
                if not isinstance(ok, bool):
                    missing_fields = [f for f in subfields if not isinstance(entry.get(f), bool)]
                    if missing_fields:
                        for field in missing_fields:
                            missing.append(f"check:{name}:{field}")
                    else:
                        missing.append(f"check:{name}")
                    normalized[name] = {**entry, "ok": None}
                elif ok is True:
                    missing_fields = [f for f in subfields if not isinstance(entry.get(f), bool)]
                    failed_fields = [f for f in subfields if entry.get(f) is False]
                    if missing_fields:
                        for field in missing_fields:
                            missing.append(f"check:{name}:{field}")
                        normalized[name] = {**entry, "ok": None}
                    elif failed_fields:
                        normalized[name] = {**entry, "ok": False}
                        failed.append(name)
                    else:
                        normalized[name] = dict(entry)
                else:
                    present_bools = {f: entry.get(f) for f in subfields if isinstance(entry.get(f), bool)}
                    missing_fields = [f for f in subfields if f not in present_bools]
                    failed_fields = [f for f, v in present_bools.items() if v is False]
                    if present_bools and missing_fields and not failed_fields:
                        for field in missing_fields:
                            missing.append(f"check:{name}:{field}")
                        normalized[name] = {**entry, "ok": None}
                    else:
                        normalized[name] = dict(entry)
                        failed.append(name)
            elif isinstance(ok, bool):
                normalized[name] = dict(entry)
                if not ok:
                    failed.append(name)
            else:
                missing.append(f"check:{name}")
                normalized[name] = {**entry, "ok": None}
        dual_focus = raw_checks.get("dualFocus")
        if isinstance(dual_focus, dict):
            normalized["dualFocus"] = dict(dual_focus)
        app_focus_loss = raw_checks.get("appFocusLoss")
        if isinstance(app_focus_loss, dict):
            normalized["appFocusLoss"] = dict(app_focus_loss)

    missing = _dedupe(missing)
    if missing:
        mode = "untested"
        quiet_note = describe_quiet_missing(missing)
        if quiet_note:
            reason = f"没测过：{quiet_note}（{'、'.join(missing)}）"
        else:
            reason = "没测过：缺少 " + "、".join(missing)
    elif failed:
        mode = "dual"
        reason = "未通过：" + "、".join(failed)
    else:
        mode = "embedded"
        reason = "四项通过且二进制摘要一致"

    return {
        "mode": mode,
        "exitCode": EXIT_CODES[mode],
        "buildDigest": app_digest if valid_app_digest else None,
        "checks": normalized,
        "missing": missing,
        "failed": failed,
        "reason": reason,
    }


def _latest_proof_paths(embed_root: Path) -> list[Path]:
    if not embed_root.is_dir():
        return []
    return sorted(embed_root.glob("proof-*/proof.json"), key=lambda p: p.parent.name, reverse=True)


def _latest_quiet_proof_paths(embed_root: Path) -> list[Path]:
    if not embed_root.is_dir():
        return []
    return sorted(embed_root.glob("proof-*/quiet-proof.json"), key=lambda p: p.parent.name, reverse=True)


def _decode_bytes(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="surrogateescape")
    return raw


def _parse_process_lines(raw: bytes | str) -> list[tuple[int, str]]:
    text = _decode_bytes(raw)
    rows: list[tuple[int, str]] = []
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            rows.append((int(parts[0]), parts[1]))
    return rows


def _list_processes() -> list[tuple[int, str]]:
    try:
        res = subprocess.run(
            ["/bin/ps", "-axww", "-o", "pid=,args="],
            capture_output=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    return _parse_process_lines(res.stdout)


def _process_list_readable(rows: list[tuple[int, str]]) -> bool:
    self_pid = os.getpid()
    return bool(rows) and any(pid == self_pid for pid, _ in rows)


def _snapshot_concat_pids(app_binary: Path, rows: list[tuple[int, str]] | None = None) -> set[int]:
    raw_bin = str(app_binary)
    resolved_bin = str(app_binary.resolve())
    proc_rows = _list_processes() if rows is None else rows
    return {
        pid for pid, args in proc_rows
        if raw_bin in args or resolved_bin in args
    }


def _find_owned_concat_pids(
    before_pids: set[int],
    app_binary: Path,
    project_dir: Path,
    rows: list[tuple[int, str]] | None = None,
) -> list[int]:
    raw_bin = str(app_binary)
    resolved_bin = str(app_binary.resolve())
    raw_proj = str(project_dir)
    resolved_proj = str(project_dir.resolve())
    proc_rows = _list_processes() if rows is None else rows
    owned: list[int] = []
    for pid, args in proc_rows:
        if pid in before_pids:
            continue
        if (raw_bin in args or resolved_bin in args) and (raw_proj in args or resolved_proj in args):
            owned.append(pid)
    return owned


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie process has already terminated and is only awaiting parent reap.
    try:
        stat_path = Path(f"/proc/{pid}/stat")
        if stat_path.is_file():
            text = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = text.rfind(")")
            if rparen != -1:
                fields = text[rparen + 2:].split()
                if fields and fields[0] == "Z":
                    return False
    except OSError:
        pass
    return True


def _terminate_owned_pids(
    pids: list[int],
    before_pids: set[int],
    *,
    grace_seconds: float = 5.0,
) -> bool:
    targets = [pid for pid in pids if pid > 0 and pid not in before_pids]
    for pid in targets:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
        except OSError:
            continue
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if all(not _pid_alive(pid) for pid in targets):
            return True
        time.sleep(0.1)
    for pid in targets:
        if _pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    kill_deadline = time.monotonic() + 2.0
    while time.monotonic() < kill_deadline:
        if all(not _pid_alive(pid) for pid in targets):
            return True
        time.sleep(0.1)
    return all(not _pid_alive(pid) for pid in targets)


def _start_test_server() -> tuple[ThreadingHTTPServer, list[JsonRecord], threading.Lock]:
    events: list[dict] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/report"):
                with lock:
                    body = json.dumps({"events": list(events)}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            html = _OTHER_HTML if self.path.startswith("/other") else _TEST_HTML
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            if self.path.startswith("/__control/shutdown"):
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if self.path.startswith("/report"):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(min(length, 65536))
                try:
                    item = json.loads(raw.decode("utf-8"))
                    if isinstance(item, dict):
                        with lock:
                            events.append(item)
                except (ValueError, UnicodeError):
                    pass
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self) -> None:  # noqa: N802
            if self.path.startswith("/report"):
                with lock:
                    events.clear()
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, events, lock


def _new_proof_dir(embed_root: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-%f")
    proof_dir = embed_root / f"proof-{stamp}"
    proof_dir.mkdir(parents=True, exist_ok=True)
    return proof_dir


def _write_proof(
    embed_root: Path,
    payload: JsonRecord,
    *,
    proof_dir: Path | None = None,
    filename: str = "proof.json",
) -> Path:
    target_dir = proof_dir if proof_dir is not None else _new_proof_dir(embed_root)
    proof_path = target_dir / filename
    write_json_atomic(proof_path, payload, sort_keys=True)
    return proof_path


def _countdown_warning(seconds: int = 5) -> None:
    print("接下来约 2 分钟会自己动鼠标和键盘，请先别碰", file=sys.stderr, flush=True)
    for remaining in range(seconds, 0, -1):
        print(f"{remaining}...", file=sys.stderr, flush=True)
        time.sleep(1)


def _user_concat_data_dir(user_home: Path | None = None) -> Path:
    base = Path.home() if user_home is None else Path(user_home)
    return base / "Library/Application Support/app.concat.editor"


def _snapshot_user_concat_data(user_home: Path | None = None) -> JsonRecord:
    """Read-only snapshot of user's app.concat.editor directory (recents.json digest + file listing)."""
    target = _user_concat_data_dir(user_home)
    try:
        if not target.exists():
            return {
                "exists": False,
                "files": [],
                "recentsSha256": None,
                "readable": True,
                "error": None,
            }
        files = sorted(
            str(entry.relative_to(target))
            for entry in target.rglob("*")
            if entry.is_file() or entry.is_symlink()
        )
        recents = target / "recents.json"
        recents_sha = file_sha256(recents) if recents.is_file() else None
        return {
            "exists": True,
            "files": files,
            "recentsSha256": recents_sha,
            "readable": True,
            "error": None,
        }
    except OSError as exc:
        return {
            "exists": None,
            "files": None,
            "recentsSha256": None,
            "readable": False,
            "error": str(exc),
        }


def _isolated_home_has_concat_data(isolated_home: Path) -> bool:
    return (Path(isolated_home) / "Library/Application Support/app.concat.editor").exists()


def _app_portable_dir(app_path: Path) -> Path:
    return Path(app_path) / "Contents/MacOS/portable"


def _is_portable_dir_present(app_path: Path) -> bool:
    portable = _app_portable_dir(app_path)
    try:
        return not portable.is_symlink() and portable.is_dir()
    except OSError:
        return False


def _is_system_app_bundle(app_path: Path) -> bool:
    try:
        resolved = Path(app_path).expanduser().resolve()
    except OSError:
        resolved = Path(app_path)
    home_apps = Path.home() / "Applications"
    for root in (Path("/Applications"), Path("/System"), home_apps):
        try:
            root_resolved = root.resolve()
        except OSError:
            root_resolved = root
        if resolved == root_resolved or root_resolved in resolved.parents:
            return True
    return False


def _clear_stale_startup_marker(
    app_path: Path,
    *,
    has_running_app_process: bool,
) -> bool:
    """Remove `<app>/Contents/MacOS/portable/startup/running` for our built bundle when idle."""
    if has_running_app_process:
        return False
    if _is_system_app_bundle(app_path):
        return False
    if not _is_portable_dir_present(app_path):
        return False
    startup_dir = _app_portable_dir(app_path) / "startup"
    running_marker = startup_dir / "running"
    try:
        if startup_dir.is_symlink() or not startup_dir.is_dir():
            return False
        if running_marker.is_symlink() or not running_marker.is_file():
            return False
        running_marker.unlink()
        return True
    except OSError:
        return False


def _check_isolation(app_path: Path, isolated_home: Path) -> tuple[bool, bool, bool]:
    """Return (isolated, portable_present, home_data_present)."""
    portable_present = _is_portable_dir_present(app_path)
    home_data_present = _isolated_home_has_concat_data(isolated_home)
    return (portable_present or home_data_present), portable_present, home_data_present


def _extract_fatal_line(text: str) -> str | None:
    last_fatal: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if "FATAL" in line:
            last_fatal = line[:500]
    return last_fatal


def describe_quiet_missing(missing: list[str] | object) -> str | None:
    """Return a human-readable Chinese explanation for known quiet-mode missing codes."""
    if not isinstance(missing, list):
        return None
    for code in (
        "quiet:dialog_blocking",
        "quiet:window_not_seen",
        "quiet:window_not_movable",
        "quiet:window_too_small",
        "quiet:app_crashed",
        "quiet:window_on_screen",
        "quiet:focus_stolen",
        "quiet:watchdog_blind",
        "quiet:home_not_isolated",
        "quiet:process_list_unreadable",
        "quiet:owned_pid_not_found",
        "quiet:user_active",
        "quiet:resize:no_size_tested",
    ):
        if code in missing:
            return QUIET_MISSING_DETAILS[code]
    return None


def describe_quiet_placement(placement: object) -> str | None:
    """Return a human-readable Chinese label for a quiet placement string."""
    if isinstance(placement, str):
        return QUIET_PLACEMENT_LABELS.get(placement)
    return None


def _format_pt_number(value: float) -> str:
    rounded = round(float(value), 1)
    if abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    return f"{rounded:.1f}"


def judge_editor_bounds_in_window(
    window_width: float,
    window_height: float,
    root_rel_x: float,
    root_rel_y: float,
    root_width: float,
    root_height: float,
    *,
    tolerance_pt: float = 1.0,
) -> JsonRecord:
    """Pure Python mirror of Swift judgeEditorBoundsInWindow (±1pt right/bottom)."""
    overflow_right = round((root_rel_x + root_width) - window_width, 1)
    overflow_bottom = round((root_rel_y + root_height) - window_height, 1)
    clipped = overflow_right > tolerance_pt or overflow_bottom > tolerance_pt
    underfilled = overflow_right < -tolerance_pt or overflow_bottom < -tolerance_pt
    if clipped:
        detail = (
            f"右边切掉 {_format_pt_number(max(0.0, overflow_right))} 点、"
            f"底下切掉 {_format_pt_number(max(0.0, overflow_bottom))} 点"
        )
        ok = False
    elif underfilled:
        detail = (
            f"右边空出 {_format_pt_number(max(0.0, -overflow_right))} 点、"
            f"底下空出 {_format_pt_number(max(0.0, -overflow_bottom))} 点"
        )
        ok = False
    else:
        detail = (
            f"剪辑区贴合窗口（右边偏差 {_format_pt_number(overflow_right)} 点、"
            f"底下偏差 {_format_pt_number(overflow_bottom)} 点）"
        )
        ok = True
    return {
        "ok": ok,
        "clipped": clipped,
        "underfilled": underfilled,
        "overflowRightPt": overflow_right,
        "overflowBottomPt": overflow_bottom,
        "detail": detail,
    }


def judge_startup_window_shrink(
    initial_width: float,
    initial_height: float,
    after_width: float,
    after_height: float,
    *,
    tolerance_pt: float = 1.0,
) -> JsonRecord:
    """Pure Python mirror of Swift judgeStartupWindowShrink (±1pt over 3s)."""
    delta_w = round(after_width - initial_width, 1)
    delta_h = round(after_height - initial_height, 1)
    shrank = delta_w < -tolerance_pt or delta_h < -tolerance_pt
    drifted = abs(delta_w) > tolerance_pt or abs(delta_h) > tolerance_pt
    ok = not drifted
    if shrank:
        detail = (
            f"启动后窗口自己变小了（{_format_pt_number(initial_width)}×{_format_pt_number(initial_height)} → "
            f"{_format_pt_number(after_width)}×{_format_pt_number(after_height)}，"
            f"宽差 {_format_pt_number(delta_w)} 点、高差 {_format_pt_number(delta_h)} 点）"
        )
    elif drifted:
        detail = (
            f"启动后窗口大小自己变了（{_format_pt_number(initial_width)}×{_format_pt_number(initial_height)} → "
            f"{_format_pt_number(after_width)}×{_format_pt_number(after_height)}，"
            f"宽差 {_format_pt_number(delta_w)} 点、高差 {_format_pt_number(delta_h)} 点）"
        )
    else:
        detail = (
            f"启动后 3 秒窗口大小稳定（{_format_pt_number(initial_width)}×{_format_pt_number(initial_height)} → "
            f"{_format_pt_number(after_width)}×{_format_pt_number(after_height)}）"
        )
    return {
        "ok": ok,
        "shrank": shrank,
        "deltaWidthPt": delta_w,
        "deltaHeightPt": delta_h,
        "detail": detail,
    }


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _normalize_quiet_resize_check(resize: JsonRecord, *, tolerance_pt: float = 1.0) -> None:
    """Enforce per-size actual-vs-requested matching and bounds verdicts on `quietResize`."""
    was_failed = resize.get("ok") is False or resize.get("result") == "没过"
    raw_bounds = resize.get("sizeBounds")
    if isinstance(raw_bounds, list) and raw_bounds and all(isinstance(row, dict) for row in raw_bounds):
        tested_rows: list[dict] = []
        untested_rows: list[dict] = []
        failed_rows: list[dict] = []
        tested_labels: list[str] = []
        untested_labels: list[str] = []
        failed_labels: list[str] = []
        overflow_r_list: list[object] = []
        overflow_b_list: list[object] = []

        for row in raw_bounds:
            raw_size = row.get("size")
            req_w = float(raw_size[0]) if isinstance(raw_size, list) and len(raw_size) == 2 and _is_number(raw_size[0]) else None
            req_h = float(raw_size[1]) if isinstance(raw_size, list) and len(raw_size) == 2 and _is_number(raw_size[1]) else None
            req_label = (
                f"{_format_pt_number(req_w)}×{_format_pt_number(req_h)}"
                if req_w is not None and req_h is not None
                else "未知尺寸"
            )
            act_w = float(row["windowWidth"]) if _is_number(row.get("windowWidth")) else None
            act_h = float(row["windowHeight"]) if _is_number(row.get("windowHeight")) else None
            screen_too_small = row.get("screenTooSmall") is True
            size_mismatched = (
                req_w is not None
                and req_h is not None
                and (
                    act_w is None
                    or act_h is None
                    or abs(act_w - req_w) > tolerance_pt
                    or abs(act_h - req_h) > tolerance_pt
                )
            )
            explicit_untested = (
                row.get("tested") is False
                or row.get("result") == "没测到"
                or (row.get("ok") is None and row.get("result") in ("没测到", "没测"))
            )
            if screen_too_small or size_mismatched or explicit_untested:
                row["tested"] = False
                row["sizeMatched"] = False
                row["ok"] = None
                row["result"] = "没测到"
                row["overflowRightPt"] = None
                row["overflowBottomPt"] = None
                detail_str = str(row.get("detail") or "")
                if screen_too_small:
                    if "这块屏幕放不下" not in detail_str or "贴合窗口" in detail_str:
                        row["detail"] = f"这块屏幕放不下（要求 {req_label}）"
                elif size_mismatched:
                    if act_w is not None and act_h is not None:
                        act_label = f"{_format_pt_number(act_w)}×{_format_pt_number(act_h)}"
                        expected_detail = f"没测到（要求 {req_label}，实际 {act_label}）"
                    else:
                        expected_detail = f"没测到（要求 {req_label}，读不到实际窗口大小）"
                    if "贴合窗口" in detail_str or "没测到" not in detail_str:
                        row["detail"] = expected_detail
                else:
                    if not detail_str or "贴合窗口" in detail_str:
                        row["detail"] = f"没测到（要求 {req_label}）"
                untested_rows.append(row)
                untested_labels.append(req_label)
                overflow_r_list.append(None)
                overflow_b_list.append(None)
                continue

            row["tested"] = True
            row["sizeMatched"] = True
            r_val = row.get("overflowRightPt")
            b_val = row.get("overflowBottomPt")
            bounds_failed = False
            if _is_number(r_val) and _is_number(b_val):
                rf = float(r_val)
                bf = float(b_val)
                if rf > tolerance_pt or bf > tolerance_pt or rf < -tolerance_pt or bf < -tolerance_pt:
                    bounds_failed = True
                    row["ok"] = False
                    row["result"] = "没过"
                    if rf > tolerance_pt or bf > tolerance_pt:
                        clip_msg = (
                            f"右边切掉 {_format_pt_number(max(0.0, rf))} 点、"
                            f"底下切掉 {_format_pt_number(max(0.0, bf))} 点"
                        )
                        if clip_msg not in str(row.get("detail") or ""):
                            row["detail"] = clip_msg
                elif row.get("ok") is False or row.get("result") == "没过":
                    bounds_failed = True
                    row["ok"] = False
                    row["result"] = "没过"
                else:
                    row["ok"] = True
                    row["result"] = "过"
            elif row.get("ok") is False or row.get("result") == "没过":
                bounds_failed = True
                row["ok"] = False
                row["result"] = "没过"
            elif row.get("ok") is True:
                row["ok"] = True
                row["result"] = "过"
            else:
                row["tested"] = False
                row["ok"] = None
                row["result"] = "没测到"
                untested_rows.append(row)
                untested_labels.append(req_label)
                overflow_r_list.append(None)
                overflow_b_list.append(None)
                continue

            tested_rows.append(row)
            tested_labels.append(req_label)
            overflow_r_list.append(r_val if _is_number(r_val) else None)
            overflow_b_list.append(b_val if _is_number(b_val) else None)
            if bounds_failed:
                failed_rows.append(row)
                failed_labels.append(req_label)

        resize["overflowRightPt"] = overflow_r_list
        resize["overflowBottomPt"] = overflow_b_list
        resize["testedSizes"] = tested_labels
        resize["untestedSizes"] = untested_labels
        resize["failedSizes"] = failed_labels

        if failed_rows:
            resize["ok"] = False
            resize["result"] = "没过"
            resize["editorBoundsOk"] = False
            first_detail = str(failed_rows[0].get("detail") or "剪辑区未贴合窗口")
            if first_detail not in str(resize.get("reason") or "") or "贴合窗口" in str(resize.get("reason") or ""):
                resize["reason"] = f"放大缩小未通过（{failed_labels[0]}：{first_detail}）"
                resize["detail"] = resize["reason"]
            return

        if not tested_rows:
            resize["ok"] = None
            resize["status"] = "untested"
            resize["result"] = "没测"
            resize["editorBoundsOk"] = None
            reason_str = str(resize.get("reason") or "")
            if not reason_str or "贴合窗口" in reason_str or was_failed or "没测到" not in reason_str:
                parts = [
                    f"{lbl}：{row.get('detail') or '没测到'}"
                    for lbl, row in zip(untested_labels, untested_rows)
                ]
                msg = f"三种大小都没测到（{'；'.join(parts)}）" if parts else "三种大小都没测到"
                resize["reason"] = msg
                resize["detail"] = msg
            return

        resize["editorBoundsOk"] = True
        non_bounds_failure = (
            resize.get("gapDetected") is True
            or (_is_number(resize.get("restoreDiff")) and float(resize["restoreDiff"]) > 0.02)
            or (
                resize.get("clickUntested") is not True
                and _is_number(resize.get("maxDeltaPt"))
                and float(resize["maxDeltaPt"]) > 2.0
            )
        )
        if non_bounds_failure:
            resize["ok"] = False
            resize["result"] = "没过"
            return

        if resize.get("ok") is None and resize.get("status") == "untested":
            return

        reclassified = was_failed
        resize["ok"] = True
        resize["result"] = "过"
        if resize.get("status") == "untested":
            resize.pop("status", None)
        reason_str = str(resize.get("reason") or "")
        if untested_rows and (
            reclassified
            or "三种尺寸" in reason_str
            or "已测" not in reason_str
            or not reason_str
        ):
            untested_parts = [
                f"{lbl}：{row.get('detail') or '没测到'}"
                for lbl, row in zip(untested_labels, untested_rows)
            ]
            msg = f"放大缩小通过（已测 {'、'.join(tested_labels)}，均贴合窗口；未测 {'、'.join(untested_parts)}）"
            resize["reason"] = msg
            resize["detail"] = msg
        return

    raw_r = resize.get("overflowRightPt")
    raw_b = resize.get("overflowBottomPt")
    r_vals = raw_r if isinstance(raw_r, list) else ([raw_r] if _is_number(raw_r) else [])
    b_vals = raw_b if isinstance(raw_b, list) else ([raw_b] if _is_number(raw_b) else [])
    for r_val, b_val in zip(r_vals, b_vals):
        if not (_is_number(r_val) and _is_number(b_val)):
            continue
        if float(r_val) > tolerance_pt or float(b_val) > tolerance_pt or float(r_val) < -tolerance_pt or float(b_val) < -tolerance_pt:
            resize["ok"] = False
            resize["result"] = "没过"
            if float(r_val) > tolerance_pt or float(b_val) > tolerance_pt:
                clip_msg = (
                    f"右边切掉 {_format_pt_number(max(0.0, float(r_val)))} 点、"
                    f"底下切掉 {_format_pt_number(max(0.0, float(b_val)))} 点"
                )
                if clip_msg not in str(resize.get("reason") or ""):
                    resize["reason"] = clip_msg
                    resize["detail"] = clip_msg
            return


def _enforce_quiet_geometry_checks(checks: JsonRecord) -> bool:
    """Verify quietResize per-size matching/bounds and quietStartupSize in quiet checks.

    Returns True if any check in `checks` is failed (`ok is False`).
    """
    if not isinstance(checks, dict):
        return False
    resize = checks.get("quietResize")
    if isinstance(resize, dict):
        _normalize_quiet_resize_check(resize)

    startup = checks.get("quietStartupSize")
    if isinstance(startup, dict):
        dw = startup.get("deltaWidthPt")
        dh = startup.get("deltaHeightPt")
        if _is_number(dw) and _is_number(dh) and (abs(float(dw)) > 1.0 or abs(float(dh)) > 1.0):
            startup["ok"] = False
            startup["result"] = "没过"

    return any(isinstance(v, dict) and v.get("ok") is False for v in checks.values())


def _strip_local_paths(text: str, *, extra_prefixes: tuple[str, ...] = ()) -> str:
    cleaned = text
    home = str(Path.home())
    for prefix in (*extra_prefixes, home):
        if prefix and prefix != "/":
            cleaned = cleaned.replace(prefix, "/__HOME__")
    for pattern in _LOCAL_PATH_PATTERNS:
        cleaned = pattern.sub("<path>", cleaned)
    return cleaned


def _sanitize_value_paths(value: object, *, extra_prefixes: tuple[str, ...] = ()) -> object:
    if isinstance(value, str):
        return _strip_local_paths(value, extra_prefixes=extra_prefixes)
    if isinstance(value, list):
        return [_sanitize_value_paths(item, extra_prefixes=extra_prefixes) for item in value]
    if isinstance(value, dict):
        return {
            _strip_local_paths(str(k), extra_prefixes=extra_prefixes): _sanitize_value_paths(
                v, extra_prefixes=extra_prefixes
            )
            for k, v in value.items()
        }
    return value


def _read_sanitized_log_tail(
    log_dir: Path,
    app_path: Path | None = None,
    *,
    count: int = 3,
    extra_prefixes: tuple[str, ...] = (),
) -> list[str]:
    candidates: list[Path] = [
        Path(log_dir) / "concat.stderr.log",
        Path(log_dir) / "concat.stdout.log",
    ]
    if app_path is not None:
        portable = _app_portable_dir(app_path)
        try:
            if not portable.is_symlink() and portable.is_dir():
                portable_logs = sorted(
                    (
                        p for p in portable.rglob("*")
                        if p.is_file() and not p.is_symlink() and p.suffix.lower() in (".log", ".txt")
                    ),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                candidates.extend(portable_logs[:3])
        except OSError:
            pass
    for path in candidates:
        try:
            if not path.is_file() or path.is_symlink():
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if not data:
            continue
        lines = [ln.strip() for ln in _decode_bytes(data).splitlines() if ln.strip()]
        if lines:
            return [
                _strip_local_paths(ln[:500], extra_prefixes=extra_prefixes)
                for ln in lines[-count:]
            ]
    return []


def _sanitize_window_lookup(
    raw_lookup: JsonRecord,
    *,
    proof_dir: Path,
    app_path: Path | None = None,
) -> JsonRecord:
    extra_prefixes = tuple(
        str(p) for p in (proof_dir, app_path) if p is not None and str(p)
    )
    sanitized = _sanitize_value_paths(raw_lookup, extra_prefixes=extra_prefixes)
    doc = dict(sanitized) if isinstance(sanitized, dict) else {}
    raw_tail = doc.get("logTail")
    if isinstance(raw_tail, list) and raw_tail:
        doc["logTail"] = [
            _strip_local_paths(str(item), extra_prefixes=extra_prefixes)
            for item in raw_tail
            if isinstance(item, str) and item.strip()
        ][-3:]
    else:
        doc["logTail"] = _read_sanitized_log_tail(
            proof_dir, app_path, count=3, extra_prefixes=extra_prefixes
        )
    raw_dialogs = doc.get("dialogs")
    if isinstance(raw_dialogs, list):
        cleaned_dialogs: list[dict] = []
        for entry in raw_dialogs:
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            for key in ("title", "text"):
                val = item.get(key)
                if isinstance(val, str):
                    item[key] = _strip_local_paths(val, extra_prefixes=extra_prefixes)[:400]
            raw_buttons = item.get("buttons")
            if isinstance(raw_buttons, list):
                item["buttons"] = [
                    _strip_local_paths(str(btn), extra_prefixes=extra_prefixes)[:400]
                    for btn in raw_buttons
                    if isinstance(btn, str)
                ]
            cleaned_dialogs.append(item)
        doc["dialogs"] = cleaned_dialogs
    return doc


def _read_fatal_crash_line(log_dir: Path, app_path: Path | None = None) -> str | None:
    candidates: list[Path] = [
        Path(log_dir) / "concat.stderr.log",
        Path(log_dir) / "concat.stdout.log",
    ]
    if app_path is not None:
        portable = _app_portable_dir(app_path)
        try:
            if not portable.is_symlink() and portable.is_dir():
                portable_logs = sorted(
                    (
                        p for p in portable.rglob("*")
                        if p.is_file() and not p.is_symlink() and p.suffix.lower() in (".log", ".txt")
                    ),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                candidates.extend(portable_logs[:3])
        except OSError as exc:
            print(f"concat_probe: portable log dir unreadable ({type(exc).__name__})", file=sys.stderr)
    for path in candidates:
        try:
            if not path.is_file() or path.is_symlink():
                continue
            data = path.read_bytes()
        except OSError as exc:
            print(f"concat_probe: log file unreadable ({type(exc).__name__})", file=sys.stderr)
            continue
        if not data:
            continue
        fatal = _extract_fatal_line(_decode_bytes(data))
        if fatal:
            return fatal
    return None


def _check_user_idle(binary: Path) -> tuple[bool, float | None, str]:
    """Ask the compiled probe binary whether the user has been idle for >= 60s."""
    try:
        res = subprocess.run([str(binary), "--check-idle"], capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return False, None, "读不到最近键盘鼠标活动时间，不启动"
    raw_text = _decode_bytes(res.stdout).strip()
    try:
        obj = json.loads(raw_text) if raw_text else None
    except ValueError:
        return False, None, "读不到最近键盘鼠标活动时间，不启动"
    if not isinstance(obj, dict):
        return False, None, "读不到最近键盘鼠标活动时间，不启动"
    detail = str(obj.get("detail") or "读不到最近键盘鼠标活动时间，不启动")
    secs_raw = obj.get("secondsSinceLastInput")
    secs = float(secs_raw) if isinstance(secs_raw, (int, float)) and not isinstance(secs_raw, bool) else None
    is_idle = obj.get("idle") is True and res.returncode == 0
    return is_idle, secs, detail


def _compare_user_concat_data(before: JsonRecord, after: JsonRecord) -> tuple[bool, bool]:
    """Return (readable, changed) for before/after read-only snapshots."""
    if not before.get("readable") or not after.get("readable"):
        return False, False
    return True, before != after


def _build_synthetic_project(
    app_path: Path,
    work_dir: Path,
    *,
    log_path: Path | None = None,
    isolated_home: Path | None = None,
) -> Path:
    """Create a real Concat project containing an 8s moving testsrc2 clip."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise BackendError("ffmpeg_unavailable")
    video_path = work_dir / "synthetic-source.mp4"
    ffmpeg_cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=8",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(video_path),
    ]
    res = subprocess.run(ffmpeg_cmd, capture_output=True, timeout=60)
    if res.returncode != 0 or not video_path.is_file() or video_path.stat().st_size == 0:
        raise BackendError(f"ffmpeg_failed:{_decode_bytes(res.stderr).strip()[-200:]}")

    project_dir = work_dir / "synthetic-project"
    mcp_log = log_path if log_path is not None else (work_dir / "synthetic-project-mcp.jsonl")
    video = concat_adapter._video_stream(video_path)
    rate = concat_adapter._video_rate(video) or Fraction(FPS)
    prev_home = os.environ.get("HOME")
    if isolated_home is not None:
        iso_home = Path(isolated_home)
        (iso_home / "Library/Application Support").mkdir(parents=True, exist_ok=True)
        os.environ["HOME"] = str(iso_home)
    try:
        with ConcatMCP(app_path, work_dir, mcp_log) as mcp:
            state = concat_adapter._create_project(mcp, project_dir, video, rate)
            tracks = sorted(state["timeline"]["tracks"], key=lambda row: row["index"])
            if not tracks:
                raise BackendError("synthetic_project_no_tracks")
            imported = mcp.call("media_import", {"path": str(project_dir), "file": str(video_path)})
            media_id = imported["createdId"]
            mcp.call(
                "clip_add",
                {
                    "path": str(project_dir),
                    "mediaId": media_id,
                    "trackId": tracks[0]["id"],
                    "start": 0,
                },
            )
            mcp.call("project_save", {"path": str(project_dir)})
            actual = mcp.call("timeline_read", {"path": str(project_dir)})
            if not (actual.get("timeline") or {}).get("clips"):
                raise BackendError("synthetic_project_empty_timeline")
            mcp.call("project_close", {"path": str(project_dir), "save": False})
    finally:
        if isolated_home is not None:
            if prev_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = prev_home
    if not (project_dir / "concat.json").is_file():
        raise BackendError("synthetic_project_missing_manifest")
    return project_dir


def run_probe(
    *,
    app: Path,
    dual: bool = False,
    quiet: bool = False,
    embed_root: Path = EMBED_ROOT,
    yes: bool = False,
) -> tuple[int, JsonRecord]:
    """Run the macOS probe against a synthetic project and persist proof.json (or quiet-proof.json)."""
    app_path = Path(app).expanduser().resolve()
    embed_root = Path(embed_root)
    proof_filename = "quiet-proof.json" if quiet else "proof.json"
    digest, digest_missing = _read_app_digest(app_path)
    base_proof: dict = {
        "schemaVersion": 1,
        "platform": sys.platform,
        "app": str(app_path),
        "appDigest": digest or None,
        "dual": bool(dual),
        "quietMode": bool(quiet),
        "checkedAt": _timestamp(),
        "permissions": {},
        "missing": list(digest_missing),
        "checks": {},
    }

    if sys.platform != "darwin":
        base_proof["missing"] = _dedupe([*base_proof["missing"], "platform:macos"])
        _write_proof(embed_root, base_proof, filename=proof_filename)
        return EXIT_CODES["untested"], base_proof

    swiftc = shutil.which("swiftc") or "/usr/bin/swiftc"
    if not Path(swiftc).is_file():
        base_proof["missing"] = _dedupe([*base_proof["missing"], "tool:swiftc"])
        _write_proof(embed_root, base_proof, filename=proof_filename)
        return EXIT_CODES["untested"], base_proof

    if digest_missing:
        _write_proof(embed_root, base_proof, filename=proof_filename)
        return EXIT_CODES["untested"], base_proof

    if not yes and not quiet:
        _countdown_warning(5)

    if quiet:
        pre_rows = _list_processes()
        if not _process_list_readable(pre_rows):
            base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:process_list_unreadable"])
            base_proof["quiet"] = {
                "cleanedUp": True,
                "ownedPids": [],
                "leftoverPids": [],
                "processListReadable": False,
            }
            _write_proof(embed_root, base_proof, filename=proof_filename)
            return EXIT_CODES["untested"], base_proof

    proof_dir = _new_proof_dir(embed_root)
    server = None
    before_pids: set[int] = set()
    project_dir: Path | None = None
    app_binary = _app_binary(app_path)
    user_data_before = _snapshot_user_concat_data() if quiet else None
    try:
        with tempfile.TemporaryDirectory(prefix="concat-probe-") as tmp:
            tmp_dir = Path(tmp)
            mcp_home = tmp_dir / "isolated-home-mcp"
            gui_home = tmp_dir / "isolated-home-gui"
            if quiet:
                (mcp_home / "Library/Application Support").mkdir(parents=True, exist_ok=True)
                (gui_home / "Library/Application Support").mkdir(parents=True, exist_ok=True)
            binary = tmp_dir / "concat_probe"
            compile_cmd = [
                swiftc, "-O", str(PROBE_SWIFT), "-o", str(binary),
                "-framework", "AppKit",
                "-framework", "ApplicationServices",
                "-framework", "CoreGraphics",
                "-framework", "Carbon",
                "-framework", "ImageIO",
                "-framework", "UniformTypeIdentifiers",
            ]
            compiled = subprocess.run(compile_cmd, capture_output=True, timeout=180)
            if compiled.returncode != 0:
                base_proof["missing"] = _dedupe([*base_proof["missing"], "probe_compile_failed"])
                base_proof["compileError"] = _decode_bytes(compiled.stderr)[-1000:]
                _write_proof(embed_root, base_proof, proof_dir=proof_dir, filename=proof_filename)
                return EXIT_CODES["untested"], base_proof

            if quiet:
                idle_ok, idle_secs, idle_detail = _check_user_idle(binary)
                if not idle_ok:
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:user_active"])
                    base_proof["detail"] = idle_detail
                    base_proof["quiet"] = {
                        "cleanedUp": True,
                        "ownedPids": [],
                        "leftoverPids": [],
                        "userIdle": {
                            "idle": False,
                            "secondsSinceLastInput": idle_secs,
                            "detail": idle_detail,
                        },
                    }
                    _write_proof(embed_root, base_proof, proof_dir=proof_dir, filename=proof_filename)
                    return EXIT_CODES["untested"], base_proof

            if not dual:
                try:
                    build_kwargs: dict = {"log_path": proof_dir / "synthetic-project-mcp.jsonl"}
                    if quiet:
                        build_kwargs["isolated_home"] = mcp_home
                    project_dir = _build_synthetic_project(app_path, tmp_dir, **build_kwargs)
                except (
                    OSError,
                    ValueError,
                    KeyError,
                    StopIteration,
                    subprocess.SubprocessError,
                    BackendError,
                ) as exc:
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "synthetic_project"])
                    base_proof["syntheticProjectError"] = str(exc)[-500:]
                    if quiet and user_data_before is not None:
                        user_data_after = _snapshot_user_concat_data()
                        readable, changed = _compare_user_concat_data(user_data_before, user_data_after)
                        base_proof["quiet"] = {"userDataChanged": changed, "userDataReadable": readable}
                        if not readable:
                            base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:user_data_unreadable"])
                        elif changed:
                            base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:user_data_changed"])
                    _write_proof(embed_root, base_proof, proof_dir=proof_dir, filename=proof_filename)
                    return EXIT_CODES["untested"], base_proof
            else:
                project_dir = tmp_dir / "synthetic-project"
                project_dir.mkdir(parents=True, exist_ok=True)
            out_json = tmp_dir / "probe-raw.json"
            mode = "quiet" if quiet else ("dual" if dual else "embed")
            cmd = [
                str(binary),
                "--mode", mode,
                "--app", str(app_path),
                "--project", str(project_dir),
                "--log-dir", str(proof_dir),
                "--out", str(out_json),
            ]
            if quiet:
                cmd.extend(["--home", str(gui_home)])
            if quiet:
                idle_ok, idle_secs, idle_detail = _check_user_idle(binary)
                if not idle_ok:
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:user_active"])
                    base_proof["detail"] = idle_detail
                    base_proof["quiet"] = {
                        "cleanedUp": True,
                        "ownedPids": [],
                        "leftoverPids": [],
                        "userIdle": {
                            "idle": False,
                            "secondsSinceLastInput": idle_secs,
                            "detail": idle_detail,
                        },
                    }
                    _write_proof(embed_root, base_proof, proof_dir=proof_dir, filename=proof_filename)
                    return EXIT_CODES["untested"], base_proof

            if not dual:
                server, _, _ = _start_test_server()
                port = server.server_address[1]
                cmd.extend([
                    "--studio-url", f"http://127.0.0.1:{port}/",
                    "--report-url", f"http://127.0.0.1:{port}/report",
                ])
            def _apply_user_data_check(quiet_info: JsonRecord) -> tuple[bool, bool]:
                if user_data_before is None:
                    return True, False
                user_data_after = _snapshot_user_concat_data()
                readable, changed = _compare_user_concat_data(user_data_before, user_data_after)
                quiet_info["userDataChanged"] = changed
                quiet_info["userDataReadable"] = readable
                if not readable:
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:user_data_unreadable"])
                elif changed:
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:user_data_changed"])
                return readable, changed

            def _cleanup_after_probe(
                extra_pids: list[int] | None = None,
            ) -> tuple[bool, list[int], list[int], bool]:
                after_rows = _list_processes()
                readable = _process_list_readable(after_rows)
                found = (
                    _find_owned_concat_pids(before_pids, app_binary, project_dir, rows=after_rows)
                    if (readable and project_dir is not None)
                    else []
                )
                targets: list[int] = []
                for pid in [*found, *(extra_pids or [])]:
                    if isinstance(pid, int) and pid > 0 and pid not in before_pids and pid not in targets:
                        targets.append(pid)
                cleaned = _terminate_owned_pids(targets, before_pids) if targets else True
                still_alive = [pid for pid in targets if _pid_alive(pid)]
                if still_alive:
                    cleaned = False
                if not readable:
                    cleaned = False
                if readable and not still_alive and not before_pids:
                    post_rows = _list_processes() if targets else after_rows
                    if _process_list_readable(post_rows):
                        remaining_bundle = _snapshot_concat_pids(app_binary, rows=post_rows)
                        _clear_stale_startup_marker(
                            app_path,
                            has_running_app_process=bool(remaining_bundle),
                        )
                return cleaned, targets, still_alive, readable

            if quiet:
                before_rows = _list_processes()
                if not _process_list_readable(before_rows):
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:process_list_unreadable"])
                    quiet_info = {
                        "cleanedUp": True,
                        "ownedPids": [],
                        "leftoverPids": [],
                        "processListReadable": False,
                    }
                    _apply_user_data_check(quiet_info)
                    base_proof["quiet"] = quiet_info
                    _write_proof(embed_root, base_proof, proof_dir=proof_dir, filename=proof_filename)
                    return EXIT_CODES["untested"], base_proof
                before_pids = _snapshot_concat_pids(app_binary, rows=before_rows)
                _clear_stale_startup_marker(
                    app_path,
                    has_running_app_process=bool(before_pids),
                )

            try:
                proc = subprocess.run(cmd, capture_output=True, timeout=300)
            except subprocess.TimeoutExpired:
                if quiet and project_dir is not None:
                    cleaned, owned, leftover_pids, proc_readable = _cleanup_after_probe()
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:timeout"])
                    if not proc_readable:
                        base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:process_list_unreadable"])
                    quiet_info = {
                        "cleanedUp": cleaned,
                        "ownedPids": owned,
                        "leftoverPids": leftover_pids,
                        "processListReadable": proc_readable,
                    }
                    _apply_user_data_check(quiet_info)
                    base_proof["quiet"] = quiet_info
                else:
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "probe_timeout"])
                _write_proof(embed_root, base_proof, proof_dir=proof_dir, filename=proof_filename)
                return EXIT_CODES["untested"], base_proof
            except KeyboardInterrupt:
                if quiet and project_dir is not None:
                    cleaned, owned, leftover_pids, proc_readable = _cleanup_after_probe()
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:interrupted"])
                    if not proc_readable:
                        base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:process_list_unreadable"])
                    quiet_info = {
                        "cleanedUp": cleaned,
                        "ownedPids": owned,
                        "leftoverPids": leftover_pids,
                        "processListReadable": proc_readable,
                    }
                    _apply_user_data_check(quiet_info)
                    base_proof["quiet"] = quiet_info
                else:
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "probe_interrupted"])
                _write_proof(embed_root, base_proof, proof_dir=proof_dir, filename=proof_filename)
                raise

            try:
                raw = json.loads(out_json.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {"missing": ["probe_output_unreadable"], "checks": {}, "permissions": {}}

            raw_missing = raw.get("missing") if isinstance(raw.get("missing"), list) else []
            base_proof["permissions"] = raw.get("permissions") if isinstance(raw.get("permissions"), dict) else {}
            base_proof["missing"] = _dedupe([*base_proof["missing"], *raw_missing])
            base_proof["checks"] = raw.get("checks") if isinstance(raw.get("checks"), dict) else {}
            if isinstance(raw.get("detail"), str) and raw["detail"].strip():
                base_proof["detail"] = raw["detail"].strip()
            if isinstance(raw.get("pasteboardUnchanged"), bool):
                base_proof["pasteboardUnchanged"] = raw["pasteboardUnchanged"]

            force_untested = False
            if quiet and project_dir is not None:
                quiet_info = dict(raw.get("quiet")) if isinstance(raw.get("quiet"), dict) else {}
                extra_pids: list[int] = []
                raw_owned = quiet_info.get("ownedPid")
                if isinstance(raw_owned, int) and not isinstance(raw_owned, bool) and raw_owned > 0:
                    extra_pids.append(raw_owned)
                raw_leftovers = quiet_info.get("leftoverPids")
                if isinstance(raw_leftovers, list):
                    for item in raw_leftovers:
                        if isinstance(item, int) and not isinstance(item, bool) and item > 0:
                            extra_pids.append(item)

                cleaned, _, leftover_pids, proc_readable = _cleanup_after_probe(extra_pids=extra_pids)
                if not proc_readable:
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:process_list_unreadable"])
                quiet_info["processListReadable"] = proc_readable
                quiet_info["leftoverPids"] = leftover_pids
                quiet_info["cleanedUp"] = bool(quiet_info.get("cleanedUp", True)) and cleaned
                readable, changed = _apply_user_data_check(quiet_info)
                if not readable or changed:
                    force_untested = True

                if "quiet:app_crashed" in base_proof["missing"] and not quiet_info.get("crash"):
                    crash_line = _read_fatal_crash_line(proof_dir, app_path)
                    if crash_line:
                        quiet_info["crash"] = crash_line
                        base_proof.setdefault("detail", crash_line)

                window_lookup_missing = (
                    "quiet:dialog_blocking" in base_proof["missing"]
                    or "quiet:window_not_seen" in base_proof["missing"]
                    or "quiet:window_not_movable" in base_proof["missing"]
                    or "quiet:window_too_small" in base_proof["missing"]
                    or "quiet:window_on_screen" in base_proof["missing"]
                )
                if not base_proof.get("detail"):
                    human_detail = describe_quiet_missing(base_proof["missing"])
                    if human_detail:
                        if "quiet:window_too_small" in base_proof["missing"]:
                            raw_lookup_for_size = quiet_info.get("windowLookup")
                            raw_steps = raw_lookup_for_size.get("steps") if isinstance(raw_lookup_for_size, dict) else None
                            if isinstance(raw_steps, list) and raw_steps:
                                last_step = raw_steps[-1]
                                if isinstance(last_step, dict):
                                    sw = last_step.get("width")
                                    sh = last_step.get("height")
                                    if (
                                        isinstance(sw, (int, float))
                                        and not isinstance(sw, bool)
                                        and isinstance(sh, (int, float))
                                        and not isinstance(sh, bool)
                                    ):
                                        human_detail = f"{human_detail}（{int(round(sw))}×{int(round(sh))}）"
                        base_proof["detail"] = human_detail
                if window_lookup_missing or isinstance(quiet_info.get("windowLookup"), dict):
                    raw_lookup = quiet_info.get("windowLookup")
                    lookup_doc = _sanitize_window_lookup(
                        raw_lookup if isinstance(raw_lookup, dict) else {},
                        proof_dir=proof_dir,
                        app_path=app_path,
                    )
                    quiet_info["windowLookup"] = lookup_doc
                    write_json_atomic(proof_dir / "window-lookup.json", lookup_doc, sort_keys=True)

                skip_isolation_check = (
                    "probe_output_unreadable" in raw_missing
                    or "quiet:watchdog_blind" in raw_missing
                    or "quiet:process_list_unreadable" in raw_missing
                    or "concat_launch_failed" in raw_missing
                    or "quiet:owned_pid_not_found" in raw_missing
                    or "quiet:app_crashed" in raw_missing
                    or "quiet:dialog_blocking" in raw_missing
                    or "quiet:window_not_seen" in raw_missing
                    or "quiet:window_not_movable" in raw_missing
                    or "quiet:window_too_small" in raw_missing
                    or "quiet:user_active" in raw_missing
                    or any(isinstance(item, str) and item.startswith("permission:") for item in raw_missing)
                )
                if not skip_isolation_check:
                    fs_isolated, portable_present, home_data_present = _check_isolation(app_path, gui_home)
                    user_data_intact = readable and not changed
                    if portable_present:
                        home_isolated = user_data_intact
                    else:
                        raw_isolated = quiet_info.get("homeIsolated", fs_isolated)
                        home_isolated = bool(raw_isolated) and home_data_present and user_data_intact
                    quiet_info["homeIsolated"] = home_isolated
                    quiet_info["portableDir"] = portable_present
                    quiet_info["isolatedHomeData"] = home_data_present
                    if not home_isolated:
                        base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:home_not_isolated"])
                        force_untested = True

                placement_val = quiet_info.get("placement")
                if isinstance(placement_val, str) and placement_val in QUIET_PLACEMENT_LABELS:
                    quiet_info["placementLabel"] = QUIET_PLACEMENT_LABELS[placement_val]
                if "forcedQuit" in quiet_info:
                    quiet_info["forcedQuit"] = bool(quiet_info["forcedQuit"])

                for hard_missing in (
                    "quiet:watchdog_blind",
                    "quiet:window_on_screen",
                    "quiet:dialog_blocking",
                    "quiet:window_not_seen",
                    "quiet:window_not_movable",
                    "quiet:window_too_small",
                    "quiet:home_not_isolated",
                    "quiet:process_list_unreadable",
                    "quiet:app_crashed",
                    "quiet:user_active",
                ):
                    if hard_missing in base_proof["missing"]:
                        force_untested = True

                base_proof["quiet"] = quiet_info
                resize_before_norm = base_proof["checks"].get("quietResize")
                resize_was_failed = (
                    isinstance(resize_before_norm, dict)
                    and (resize_before_norm.get("ok") is False or resize_before_norm.get("result") == "没过")
                )
                quiet_any_failed = _enforce_quiet_geometry_checks(base_proof["checks"])
                resize_after_norm = base_proof["checks"].get("quietResize")
                quiet_resize_untested = (
                    isinstance(resize_after_norm, dict)
                    and resize_after_norm.get("ok") is None
                    and (
                        resize_after_norm.get("status") == "untested"
                        or resize_after_norm.get("result") == "没测"
                    )
                )
                quiet_resize_reclassified_pass = (
                    resize_was_failed
                    and isinstance(resize_after_norm, dict)
                    and resize_after_norm.get("ok") is True
                )
                if quiet_resize_untested and not any(
                    isinstance(item, str) and item.startswith("quiet:capture_unavailable:resize")
                    for item in base_proof["missing"]
                ):
                    base_proof["missing"] = _dedupe([*base_proof["missing"], "quiet:resize:no_size_tested"])
            else:
                quiet_any_failed = False
                quiet_resize_untested = False
                quiet_resize_reclassified_pass = False

            _write_proof(embed_root, base_proof, proof_dir=proof_dir, filename=proof_filename)
            if force_untested:
                return EXIT_CODES["untested"], base_proof
            if quiet and quiet_any_failed:
                return EXIT_CODES["dual"], base_proof
            if quiet and quiet_resize_untested:
                return EXIT_CODES["untested"], base_proof
            if quiet and quiet_resize_reclassified_pass and proc.returncode == EXIT_CODES["dual"] and not base_proof["missing"]:
                return EXIT_CODES["embedded"], base_proof
            if proc.returncode in (0, 3, 4):
                return proc.returncode, base_proof
            return EXIT_CODES["untested"], base_proof
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


def _read_latest_quiet_summary(embed_root: Path) -> JsonRecord | None:
    quiet_paths = _latest_quiet_proof_paths(embed_root)
    if not quiet_paths:
        return None
    latest = quiet_paths[0]
    try:
        obj = json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return {"status": "unreadable", "path": str(latest)}
    if not isinstance(obj, dict):
        return {"status": "unreadable", "path": str(latest)}
    missing_list = obj.get("missing") if isinstance(obj.get("missing"), list) else []
    detail = obj.get("detail") if isinstance(obj.get("detail"), str) and obj["detail"].strip() else None
    if detail is None:
        detail = describe_quiet_missing(missing_list)
    summary = {
        "status": "present",
        "path": str(latest),
        "checkedAt": obj.get("checkedAt"),
        "missing": missing_list,
        "checks": obj.get("checks") if isinstance(obj.get("checks"), dict) else {},
        "quiet": obj.get("quiet") if isinstance(obj.get("quiet"), dict) else {},
    }
    if detail:
        summary["detail"] = detail
    return summary


def write_verdict(
    *,
    embed_root: Path = EMBED_ROOT,
    mode_file: Path | None = None,
    app: Path | None = None,
) -> tuple[int, JsonRecord]:
    """Read the latest embed proof.json (plus dualFocus if run --dual followed), write mode.json."""
    embed_root = Path(embed_root)
    target_mode_file = Path(mode_file) if mode_file is not None else embed_root / "mode.json"
    candidates = _latest_proof_paths(embed_root)
    quiet_summary = _read_latest_quiet_summary(embed_root)
    checked_at = _timestamp()

    if not candidates:
        reason = "没测过：找不到 proof.json"
        if quiet_summary is not None:
            reason = "没测过：只有 quiet-proof.json，缺少正常档四项 proof.json"
        verdict = {
            "mode": "untested",
            "app": str(app) if app is not None else None,
            "buildDigest": None,
            "proofDigest": None,
            "checkedAt": checked_at,
            "checks": {name: {"ok": None, "detail": "未测"} for name in REQUIRED_CHECKS},
            "missing": ["proof_missing"],
            "failed": [],
            "reason": reason,
        }
        if quiet_summary is not None:
            verdict["quiet"] = quiet_summary
        write_json_atomic(target_mode_file, verdict, sort_keys=True)
        return EXIT_CODES["untested"], verdict

    proof_path: Path | None = None
    proof: object = None
    proof_digest: str | None = None
    latest_dual_focus: dict | None = None

    for candidate in candidates:
        try:
            raw_bytes = candidate.read_bytes()
            cand_digest = file_sha256(candidate)
            cand_obj = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, ValueError, UnicodeError):
            # Never skip past a corrupt latest proof to reuse an older green one.
            verdict = {
                "mode": "untested",
                "app": str(app) if app is not None else None,
                "buildDigest": None,
                "proofDigest": None,
                "checkedAt": checked_at,
                "checks": {name: {"ok": None, "detail": "证据不可读"} for name in REQUIRED_CHECKS},
                "missing": ["proof_unreadable"],
                "failed": [],
                "reason": "没测过：最新的 proof.json 读取失败",
            }
            write_json_atomic(target_mode_file, verdict, sort_keys=True)
            return EXIT_CODES["untested"], verdict
        if isinstance(cand_obj, dict) and cand_obj.get("dual") is True:
            cand_checks = cand_obj.get("checks")
            if latest_dual_focus is None and isinstance(cand_checks, dict) and isinstance(cand_checks.get("dualFocus"), dict):
                latest_dual_focus = dict(cand_checks["dualFocus"])
            continue
        proof_path = candidate
        proof = cand_obj
        proof_digest = cand_digest
        break

    if proof_path is None:
        checks = {name: {"ok": None, "detail": "未测"} for name in REQUIRED_CHECKS}
        if latest_dual_focus is not None:
            checks["dualFocus"] = latest_dual_focus
        verdict = {
            "mode": "untested",
            "app": str(app) if app is not None else None,
            "buildDigest": None,
            "proofDigest": None,
            "checkedAt": checked_at,
            "checks": checks,
            "missing": ["embed_proof_missing"],
            "failed": [],
            "reason": "没测过：只有双窗记录，缺少同窗四项 proof.json",
        }
        write_json_atomic(target_mode_file, verdict, sort_keys=True)
        return EXIT_CODES["untested"], verdict

    app_value = str(app) if app is not None else (proof.get("app") if isinstance(proof, dict) else None)
    app_digest = ""
    extra_missing: list[str] = []
    if isinstance(app_value, str) and app_value:
        app_digest, extra_missing = _read_app_digest(Path(app_value))
    else:
        extra_missing.append("app_path_missing")

    # Merge dualFocus and any app binary lookup failures before calling pure verdict function.
    proof_for_judge = dict(proof) if isinstance(proof, dict) else proof
    if isinstance(proof_for_judge, dict):
        if latest_dual_focus is not None:
            merged_checks = dict(proof_for_judge.get("checks")) if isinstance(proof_for_judge.get("checks"), dict) else {}
            merged_checks.setdefault("dualFocus", latest_dual_focus)
            proof_for_judge["checks"] = merged_checks
        if extra_missing:
            existing_missing = proof_for_judge.get("missing") if isinstance(proof_for_judge.get("missing"), list) else []
            proof_for_judge["missing"] = _dedupe([*existing_missing, *extra_missing])

    judged = probe_embedding(proof_for_judge, app_digest)
    mode_doc = {
        "mode": judged["mode"],
        "app": app_value,
        "buildDigest": judged["buildDigest"],
        "proofDigest": proof_digest,
        "checkedAt": checked_at,
        "checks": judged["checks"],
        "missing": judged["missing"],
        "failed": judged["failed"],
        "reason": judged["reason"],
    }
    if quiet_summary is not None:
        mode_doc["quiet"] = quiet_summary
    write_json_atomic(target_mode_file, mode_doc, sort_keys=True)
    return judged["exitCode"], mode_doc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Concat embedded Studio chrome probe")
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Build Concat with the embed patch")
    p_build.add_argument("--isolated-root", type=Path, default=concat_build.ROOT)
    p_build.add_argument("--link-only", action="store_true")

    p_run = sub.add_parser("run", help="Run the embed, dual-window, or quiet probe")
    p_run.add_argument("--app", type=Path, required=True)
    p_run.add_argument("--dual", action="store_true")
    p_run.add_argument("--quiet", action="store_true")
    p_run.add_argument("--embed-root", type=Path, default=EMBED_ROOT)
    p_run.add_argument("--yes", action="store_true", help="Skip the 5-second countdown warning")

    p_verdict = sub.add_parser("verdict", help="Judge the latest proof.json and write mode.json")
    p_verdict.add_argument("--app", type=Path, default=None)
    p_verdict.add_argument("--embed-root", type=Path, default=EMBED_ROOT)
    p_verdict.add_argument("--mode-file", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.command == "build":
        result = concat_build.build_on_devbox(
            args.isolated_root, profile="embed", link_only=args.link_only
        )
        print(result["app"])
        return 0
    if args.command == "run":
        code, proof = run_probe(
            app=args.app,
            dual=args.dual,
            quiet=args.quiet,
            embed_root=args.embed_root,
            yes=args.yes,
        )
        print(json.dumps(proof, ensure_ascii=False))
        return code
    if args.command == "verdict":
        code, mode_doc = write_verdict(
            embed_root=args.embed_root, mode_file=args.mode_file, app=args.app
        )
        print(json.dumps(mode_doc, ensure_ascii=False))
        return code
    return 2


if __name__ == "__main__":
    sys.exit(main())
