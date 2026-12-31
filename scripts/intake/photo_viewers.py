#!/usr/bin/env python3
"""Registered photo viewer adapters (ags / ccs / cdx) with fail-closed authorization.

目前仅开放 ``ags-4``（Antigravity 4 号）。
``ccs-3``（``claude -p``）与 ``cdx-2``（``codex exec``）的命令和环境适配已按约束实现并用假命令测试，
但**没有实测过**，且在登记表中为 ``enabled=False``；未开放的一家不能经环境变量、命令行参数或配置文件打开。
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from types import FrameType


@dataclass(frozen=True)
class PhotoViewer:
    """Read-only registry entry describing a single allowed/candidate viewer."""

    viewer_id: str
    tool: str  # "ags" | "ccs" | "cdx"
    account: int
    model: str
    enabled: bool
    authorization: str


DEFAULT_VIEWER_ID = "ags-4"

# Only editing this code table can enable a viewer; no env var, CLI flag, or config file overrides it.
VIEWERS: Mapping[str, PhotoViewer] = MappingProxyType({
    "ags-4": PhotoViewer(
        viewer_id="ags-4",
        tool="ags",
        account=4,
        model="gemini-helium-high",
        enabled=True,
        authorization="用户 2026-12-31 授权：Antigravity 4 号用于看去拍摄信息后的照片小图与核验假图",
    ),
    "ccs-3": PhotoViewer(
        viewer_id="ccs-3",
        tool="ccs",
        account=3,
        model="claude-opus-5-6",
        enabled=False,
        authorization="未开放：待用户明确授权看照片后再改代码开启（没有实测过）",
    ),
    "cdx-2": PhotoViewer(
        viewer_id="cdx-2",
        tool="cdx",
        account=2,
        model="gpt-6.3-astra",
        enabled=False,
        authorization="未开放：待用户明确授权看照片后再改代码开启（没有实测过）",
    ),
})

DEFAULT_VIEWER: PhotoViewer = VIEWERS[DEFAULT_VIEWER_ID]

_DEFAULT_BINS: Mapping[str, str] = MappingProxyType({
    "ags": "agy",
    "ccs": "claude",
    "cdx": "codex",
})

_ACCOUNT_DIR_RE = re.compile(r"^\.agy-account(\d+)$")

# Strip pay-per-use API keys and base-URL overrides from ALL viewer environments so subscription CLIs
# never accidentally bill an API key or route through a pay-per-use relay.
_PAY_PER_USE_ENV_KEYS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_ORG_ID",
    "OPENAI_PROJECT",
    "CODEX_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "HARNESS_API_KEY",
    "HARNESS_RELAY_API_KEY",
)

_PAY_PER_USE_ENV_SUFFIXES: tuple[str, ...] = (
    "_API_KEY",
    "_AUTH_TOKEN",
    "_BASE_URL",
)


def _strip_pay_per_use_env(env: dict[str, str]) -> None:
    """Remove explicit pay-per-use env keys and any *_API_KEY / *_AUTH_TOKEN / *_BASE_URL overrides."""
    for key in _PAY_PER_USE_ENV_KEYS:
        env.pop(key, None)
    for key in list(env.keys()):
        if key.upper().endswith(_PAY_PER_USE_ENV_SUFFIXES):
            env.pop(key, None)

_NOT_LOGGED_IN_MARKERS = (
    "authentication required",
    "not logged in",
    "not logged into antigravity",
    "invalid_grant",
    "token has been expired or revoked",
    "登录已失效",
    "没登录",
    "未登录",
)

_QUOTA_MARKERS = (
    "quota",
    "resource_exhausted",
    "rate limit",
    "too many requests",
    "429",
    "额度已用满",
    "额度用满",
    "usage limit",
    "limit reached",
    "exhausted",
)

_TIMEOUT_MARKERS = (
    "print-timeout",
    "timed out",
    "deadline exceeded",
    "超时",
)


def display_name(viewer: PhotoViewer) -> str:
    """Human-readable Chinese label for a viewer entry."""
    if viewer.tool == "ags":
        return f"Antigravity {viewer.account} 号"
    if viewer.tool == "ccs":
        return f"Claude {viewer.account} 号"
    if viewer.tool == "cdx":
        return f"Codex {viewer.account} 号"
    return viewer.viewer_id


def resolve_viewer(viewer_id: str | None = None) -> tuple[PhotoViewer | None, str | None]:
    """Resolve an authorized viewer from the read-only registry; never falls back to another viewer."""
    if viewer_id is None:
        spec = VIEWERS.get(DEFAULT_VIEWER_ID)
        if spec is None:
            return None, "invalid_argument"
        if not spec.enabled:
            return None, "viewer_not_authorized"
        return spec, None
    if not isinstance(viewer_id, str) or not viewer_id.strip():
        return None, "invalid_argument"
    spec = VIEWERS.get(viewer_id)
    if spec is None:
        return None, "invalid_argument"
    if not spec.enabled:
        return None, "viewer_not_authorized"
    return spec, None


def _ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise OSError("refusing symlink directory")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def _no_browser_dir() -> Path:
    shim_dir = Path(tempfile.gettempdir()) / f"agy-no-browser-{os.getuid()}"
    shim = shim_dir / "open"
    body = "#!/bin/sh\n# viewing must not open a browser for sign-in\nexit 0\n"
    try:
        _ensure_private_dir(shim_dir)
        if not shim.is_file() or shim.read_text(encoding="utf-8") != body:
            tmp = shim_dir / f".open.{os.getpid()}.tmp"
            tmp.write_text(body, encoding="utf-8")
            os.chmod(tmp, 0o755)
            os.replace(tmp, shim)
    except OSError:
        pass
    return shim_dir


def _load_proxy_env(base_env: dict[str, str], *, use_agent_proxy: bool) -> None:
    if not use_agent_proxy:
        return
    if base_env.get("AGENT_PROXY") == "off":
        return
    if base_env.get("https_proxy") or base_env.get("HTTPS_PROXY"):
        return
    configured = base_env.get("DESK_AGENT_PROXY", "").strip()
    if configured:
        proxy_path = Path(configured)
        if not proxy_path.is_absolute() or not proxy_path.is_file():
            return
    else:
        found = shutil.which("agent-proxy", path=base_env.get("PATH", ""))
        if not found:
            return
        proxy_path = Path(found)
    try:
        done = subprocess.run(
            [str(proxy_path), "--print"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if done.returncode != 0:
        return
    for line in done.stdout.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k in {"HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy"} and v:
            base_env[k] = v


def _read_disabled_accounts(real_home: Path) -> tuple[set[int] | None, str | None]:
    """Read disabled ags accounts strictly (BE-11).

    Only a genuinely absent file (FileNotFoundError) means no accounts are disabled.
    Symlinks, non-regular files, permission/I/O errors, invalid UTF-8, or corrupt entries
    fail closed with ``account_status_unreadable``.
    """
    env_path = os.environ.get("AGY_DISABLED_FILE")
    disabled_path = Path(env_path) if env_path else real_home / ".config" / "claude-accounts" / "agy-disabled.txt"
    try:
        st = disabled_path.lstat()
    except FileNotFoundError:
        return set(), None
    except OSError:
        return None, "account_status_unreadable"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, "account_status_unreadable"
    try:
        text = disabled_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None, "account_status_unreadable"
    accounts: set[int] = set()
    for line in text.splitlines():
        for word in line.split("#", 1)[0].split():
            if not word.isdigit():
                return None, "account_status_unreadable"
            num = int(word)
            if num <= 0:
                return None, "account_status_unreadable"
            accounts.add(num)
    return accounts, None


def _read_login_email(home: Path) -> str | None:
    log_dir = home / ".gemini" / "antigravity-cli" / "log"
    try:
        if not log_dir.is_dir():
            return None
        logs = sorted(log_dir.glob("cli-*.log"), key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for log in logs[:3]:
        try:
            found = re.findall(r"applyAuthResult: email=([^,\s]+)", log.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if found:
            return found[-1]
    return None


def _check_ags_crosstalk(real_home: Path, account_home: Path, account: int) -> str | None:
    if (account_home / "Library" / "Keychains").is_symlink():
        return "account_crosstalk"
    email = _read_login_email(account_home)
    if email is None:
        return None
    candidates: list[Path] = [real_home]
    try:
        for entry in real_home.iterdir():
            match = _ACCOUNT_DIR_RE.match(entry.name)
            if match and entry.is_dir() and int(match.group(1)) != account:
                candidates.append(entry)
    except OSError:
        return None
    for other_home in candidates:
        if _read_login_email(other_home) == email:
            return "account_crosstalk"
    return None


def build_command(
    viewer: PhotoViewer,
    *,
    run_dir: Path,
    prompt: str,
    timeout_sec: float,
    cli_command: Sequence[str] | None = None,
) -> list[str]:
    """Build the CLI argv for ``viewer`` operating inside ``run_dir``.

    - ``ags``: preserves existing ``agy -p`` flags verbatim.
    - ``ccs``: ``claude -p`` restricted to Read/Write with MCP/session persistence disabled（没有实测过）.
    - ``cdx``: ``codex exec`` no web search, workspace-write restricted to ``run_dir``（2026-12-31 实测过）.
    """
    if viewer.tool not in _DEFAULT_BINS:
        raise ValueError(f"unsupported viewer tool: {viewer.tool!r}")
    prefix = list(cli_command) if cli_command is not None else [_DEFAULT_BINS[viewer.tool]]

    if viewer.tool == "ags":
        timeout_int = max(1, int(math.ceil(timeout_sec)))
        return [
            *prefix,
            "-p",
            prompt,
            "--model",
            viewer.model,
            "--output-format",
            "text",
            "--disable-slash-commands",
            "--dangerously-skip-permissions",
            "--print-timeout",
            f"{timeout_int}s",
        ]

    if viewer.tool == "ccs":
        # 没有实测过：按 claude -p 约束参数拼装，仅开放 Read/Write 并禁用 MCP 与会话持久化。
        return [
            *prefix,
            "-p",
            "--model",
            viewer.model,
            "--output-format",
            "text",
            "--permission-mode",
            "acceptEdits",
            "--tools",
            "Read,Write",
            "--allowedTools",
            "Read,Write",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--no-session-persistence",
            "--",
            prompt,
        ]

    # viewer.tool == "cdx"
    # 2026-12-31 假图和 3 个视频实测过；本机包装脚本不收 service_tier，常速由 prepare_env 的 CODEX_FAST=0 指定。
    run_dir_str = str(run_dir)
    return [
        *prefix,
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "--model",
        viewer.model,
        "-C",
        run_dir_str,
        "-c",
        'web_search="disabled"',
        "-c",
        'approval_policy="never"',
        "-c",
        'sandbox_mode="workspace-write"',
        "-c",
        f"sandbox_workspace_write.writable_roots={json.dumps([run_dir_str])}",
        "-c",
        "sandbox_workspace_write.network_access=false",
        "-c",
        "sandbox_workspace_write.exclude_tmpdir_env_var=true",
        "-c",
        "sandbox_workspace_write.exclude_slash_tmp=true",
        "--",
        prompt,
    ]


def prepare_env(
    viewer: PhotoViewer,
    real_home: Path,
    *,
    use_agent_proxy: bool = True,
) -> tuple[dict[str, str] | None, str | None]:
    """Prepare isolated subprocess environment and run tool-specific preflight checks."""
    if viewer.tool == "ags":
        disabled, disabled_err = _read_disabled_accounts(real_home)
        if disabled_err is not None or disabled is None:
            return None, disabled_err or "account_status_unreadable"
        if viewer.account in disabled:
            return None, "account_disabled"
        account_home = real_home / f".agy-account{viewer.account}"
        if not account_home.is_dir():
            return None, "not_logged_in"
        crosstalk_err = _check_ags_crosstalk(real_home, account_home, viewer.account)
        if crosstalk_err is not None:
            return None, crosstalk_err

        env = dict(os.environ)
        env.pop("LOCAL_MEDIA_ROOT", None)
        _strip_pay_per_use_env(env)
        env["HOME"] = str(account_home)
        env["HARNESS_AGENT_TOOL"] = "ags"
        env["HARNESS_AGENT_ACCOUNT"] = str(viewer.account)
        env["BROWSER"] = "true"
        env["FREEFALL_OFF"] = "1"
        env["PATH"] = os.pathsep.join([str(_no_browser_dir()), env.get("PATH", "")])
        _load_proxy_env(env, use_agent_proxy=use_agent_proxy)
        return env, None

    if viewer.tool == "ccs":
        # 没有实测过：设置 CLAUDE_CONFIG_DIR 并移除按量付费密钥，避免误走付费 API。
        config_dir = real_home / (".claude" if viewer.account == 1 else f".claude-account{viewer.account}")
        if config_dir.is_symlink() or not config_dir.is_dir():
            return None, "not_logged_in"
        env = dict(os.environ)
        env.pop("LOCAL_MEDIA_ROOT", None)
        env.pop("CLAUDECODE", None)
        _strip_pay_per_use_env(env)
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        env["HARNESS_AGENT_TOOL"] = "ccs"
        env["HARNESS_AGENT_ACCOUNT"] = str(viewer.account)
        env["BROWSER"] = "true"
        env["PATH"] = os.pathsep.join([str(_no_browser_dir()), env.get("PATH", "")])
        _load_proxy_env(env, use_agent_proxy=use_agent_proxy)
        return env, None

    if viewer.tool == "cdx":
        # 设置 CODEX_HOME、常速（CODEX_FAST=0）并移除按量付费密钥，避免误走付费 API。
        codex_home = real_home / (".codex" if viewer.account == 1 else f".codex-account{viewer.account}")
        if codex_home.is_symlink() or not codex_home.is_dir():
            return None, "not_logged_in"
        env = dict(os.environ)
        env.pop("LOCAL_MEDIA_ROOT", None)
        env["CODEX_FAST"] = "0"
        env.pop("CODEX_FAST_REASON", None)
        _strip_pay_per_use_env(env)
        env["CODEX_HOME"] = str(codex_home)
        env["HARNESS_AGENT_TOOL"] = "cdx"
        env["HARNESS_AGENT_ACCOUNT"] = str(viewer.account)
        env["BROWSER"] = "true"
        env["PATH"] = os.pathsep.join([str(_no_browser_dir()), env.get("PATH", "")])
        _load_proxy_env(env, use_agent_proxy=use_agent_proxy)
        return env, None

    return None, "invalid_argument"


def _classify_cli_output(rc: int, stdout: str, stderr: str) -> str | None:
    if rc < 0 or rc in (130, 137, 143):
        return "interrupted"
    combined = f"{stdout}\n{stderr}".lower()
    if any(m in combined for m in _NOT_LOGGED_IN_MARKERS):
        return "not_logged_in"
    if any(m in combined for m in _QUOTA_MARKERS):
        return "quota_exhausted"
    if any(m in combined for m in _TIMEOUT_MARKERS) and rc != 0:
        return "timeout"
    if rc != 0:
        return "cli_failed"
    return None


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def run_in_dir(
    viewer: PhotoViewer,
    run_dir: Path | str,
    *,
    prompt: str,
    env: Mapping[str, str],
    timeout_sec: float,
    cli_command: Sequence[str] | None = None,
) -> str | None:
    """Run ``viewer`` inside a prepared directory; leaves output files in ``run_dir`` for caller parsing.

    Independent of photo batches so video segment viewing can reuse it directly.
    Returns ``None`` on success, or an error code string on failure.
    """
    if not viewer.enabled:
        return "viewer_not_authorized"
    target_dir = Path(run_dir)
    if target_dir.is_symlink() or not target_dir.is_dir():
        return "invalid_argument"
    if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or timeout_sec <= 0:
        return "invalid_argument"

    try:
        cmd = build_command(
            viewer,
            run_dir=target_dir,
            prompt=prompt,
            timeout_sec=timeout_sec,
            cli_command=cli_command,
        )
    except ValueError:
        return "invalid_argument"

    proc: subprocess.Popen[str] | None = None
    prev_sigterm = None
    interrupted_flag = False

    def _on_sigterm(_signum: int, _frame: FrameType) -> None:
        nonlocal interrupted_flag
        interrupted_flag = True
        if proc is not None:
            _kill_process_group(proc)
        raise KeyboardInterrupt()

    try:
        prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
    except (ValueError, OSError):
        prev_sigterm = None

    try:
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(target_dir),
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except OSError:
            return "cli_unavailable"

        try:
            stdout, stderr = proc.communicate(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
            try:
                proc.communicate(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                pass
            return "timeout"
        except KeyboardInterrupt:
            _kill_process_group(proc)
            try:
                proc.communicate(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                pass
            return "interrupted"

        if interrupted_flag:
            return "interrupted"
        return _classify_cli_output(proc.returncode, stdout or "", stderr or "")
    finally:
        if prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except (ValueError, OSError):
                pass
