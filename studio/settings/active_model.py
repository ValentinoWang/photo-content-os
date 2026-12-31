"""Versioned, atomic persistence for the active local creative CLI model."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from scripts.atomic_write import write_json_atomic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Literal, TypedDict
    from scripts.json_types import JsonRecord

    class ModelChoice(TypedDict):
        schema_version: int
        revision: int
        provider: str
        label: str
        source: str


    class CliAvailability(TypedDict):
        provider: str
        label: str
        status: Literal["not_installed", "not_logged_in", "ready"]
        available: bool
        statusText: str
        help: str | None


    class ModelSnapshot(TypedDict):
        activeModel: ModelChoice
        options: list[CliAvailability]


ACTIVE_MODEL_SCHEMA_VERSION = 1
ACTIVE_MODEL_FILENAME = "active-model.json"
DEFAULT_ACTIVE_PROVIDER = "codex_cli"
SUPPORTED_ACTIVE_PROVIDERS = ("codex_cli", "claude_cli")
PROVIDER_LABELS = {
    "codex_cli": "Codex",
    "claude_cli": "Claude Code",
}
_INSTALL_HELP = {
    "codex_cli": "请先安装 Codex（运行 npm i -g @openai/codex），装好后再回来点「再查一次」。",
    "claude_cli": "请先安装 Claude Code（运行 npm i -g @anthropic-ai/claude-code），装好后再回来点「再查一次」。",
}
_LOGIN_HELP = {
    "codex_cli": "在终端里输入 codex login，按提示登录一次，再回来点「再查一次」",
    "claude_cli": "在终端里输入 claude，按提示登录一次，再回来点「再查一次」",
}
_BIN_ENV = {
    "codex_cli": ("OPENCLAW_CODEX_BIN", "codex"),
    "claude_cli": ("OPENCLAW_CLAUDE_BIN", "claude"),
}
_PROBE_TIMEOUT_SEC = 5

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[Path, threading.RLock] = {}


def _path_lock(path: Path) -> threading.RLock:
    resolved = path.expanduser().resolve()
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[resolved] = lock
        return lock


class ActiveModelError(ValueError):
    """Error raised when the active CLI model choice cannot be read or saved."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def normalize_provider(value: object) -> str:
    if not isinstance(value, str):
        raise ActiveModelError("active_model_invalid", "只能选 Codex 或 Claude Code")
    raw = value.strip().lower()
    if raw in {"codex", "codex_cli", "codex-cli"}:
        return "codex_cli"
    if raw in {"claude", "claude_cli", "claude-cli"}:
        return "claude_cli"
    raise ActiveModelError("active_model_invalid", "只能选 Codex 或 Claude Code")


def provider_label(provider: str) -> str:
    canonical = normalize_provider(provider)
    return PROVIDER_LABELS[canonical]


def _choice_path(settings_dir: Path | str) -> Path:
    return Path(settings_dir).expanduser().resolve() / ACTIVE_MODEL_FILENAME


def _public_choice(provider: str, revision: int, *, source: str) -> ModelChoice:
    return {
        "schema_version": ACTIVE_MODEL_SCHEMA_VERSION,
        "revision": revision,
        "provider": provider,
        "label": PROVIDER_LABELS[provider],
        "source": source,
    }


def read_choice(settings_dir: Path | str) -> ModelChoice:
    """Read the selected local CLI model. Missing means default Codex; corrupt fails closed."""
    path = _choice_path(settings_dir)
    lock = _path_lock(path)
    with lock:
        if path.is_symlink():
            raise ActiveModelError("active_model_unreadable", "当前选择的模型读不到，请检查设置文件。")
        if not path.exists():
            return _public_choice(DEFAULT_ACTIVE_PROVIDER, 1, source="default")
        if not path.is_file():
            raise ActiveModelError("active_model_unreadable", "当前选择的模型读不到，请检查设置文件。")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ActiveModelError("active_model_unreadable", "当前选择的模型读不到，请检查设置文件。") from exc
        if not isinstance(payload, dict) or set(payload) != {"schema_version", "revision", "provider"}:
            raise ActiveModelError("active_model_unreadable", "当前选择的模型读不到，设置格式不对。")
        if payload["schema_version"] != ACTIVE_MODEL_SCHEMA_VERSION:
            raise ActiveModelError("active_model_unreadable", "当前选择的模型版本不对，请重新选择。")
        revision = payload["revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ActiveModelError("active_model_unreadable", "当前选择的模型记录不对，请重新选择。")
        provider = payload["provider"]
        if provider not in SUPPORTED_ACTIVE_PROVIDERS:
            raise ActiveModelError("active_model_unreadable", "当前选择的模型不支持，请重新选择。")
        return _public_choice(provider, revision, source="saved")


def save_choice(
    settings_dir: Path | str,
    provider: object,
    *,
    expected_revision: int | None = None,
) -> ModelChoice:
    """Atomically save the active local CLI model choice with optional CAS."""
    canonical = normalize_provider(provider)
    if expected_revision is not None and (
        isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1
    ):
        raise ActiveModelError("revision_invalid", "expectedRevision 必须是正整数")
    path = _choice_path(settings_dir)
    lock = _path_lock(path)
    with lock:
        current = read_choice(settings_dir)
        if expected_revision is not None and current["revision"] != expected_revision:
            raise ActiveModelError("revision_conflict", "模型选择刚被改过，请重新读取后再试。")
        next_revision = current["revision"] + 1
        record: JsonRecord = {
            "schema_version": ACTIVE_MODEL_SCHEMA_VERSION,
            "revision": next_revision,
            "provider": canonical,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            write_json_atomic(
                path,
                record,
                random_temp=True,
                temp_prefix=f".{ACTIVE_MODEL_FILENAME}.",
                temp_suffix=".tmp",
                sort_keys=True,
                fsync=True,
                newline="\n",
                cleanup="always",
                ignore_cleanup_errors=True,
                create_parent=False,
            )
        except OSError as exc:
            raise ActiveModelError("active_model_unavailable", "模型选择没能保存，请稍后重试。") from exc
        return _public_choice(canonical, next_revision, source="saved")


def _probe_one_cli(provider: str) -> CliAvailability:
    """Check install and login status locally without making any model request."""
    env_var, default_bin = _BIN_ENV[provider]
    bin_name = os.getenv(env_var) or default_bin
    executable = shutil.which(bin_name)
    label = PROVIDER_LABELS[provider]
    if not executable:
        return {
            "provider": provider,
            "label": label,
            "status": "not_installed",
            "available": False,
            "statusText": "还没装",
            "help": _INSTALL_HELP[provider],
        }
    child_env = os.environ.copy()
    if provider == "claude_cli":
        child_env.pop("CLAUDECODE", None)
        if os.getenv("OPENCLAW_CLAUDE_CONFIG_DIR"):
            child_env["CLAUDE_CONFIG_DIR"] = os.environ["OPENCLAW_CLAUDE_CONFIG_DIR"]
        args = [executable, "auth", "status"]
    else:
        args = [executable, "login", "status"]
    try:
        completed = subprocess.run(
            args,
            env=child_env,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=_PROBE_TIMEOUT_SEC,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {
            "provider": provider,
            "label": label,
            "status": "not_logged_in",
            "available": False,
            "statusText": "装了，没登录",
            "help": _LOGIN_HELP[provider],
        }
    combined = f"{completed.stdout or ''}\n{completed.stderr or ''}".strip()
    logged_in = _interpret_login_status(provider, completed.returncode, combined)
    if logged_in:
        return {
            "provider": provider,
            "label": label,
            "status": "ready",
            "available": True,
            "statusText": "这台电脑已登录",
            "help": "",
        }
    return {
        "provider": provider,
        "label": label,
        "status": "not_logged_in",
        "available": False,
        "statusText": "装了，没登录",
        "help": _LOGIN_HELP[provider],
    }


def _interpret_login_status(provider: str, returncode: int, output: str) -> bool:
    lowered = output.lower()
    if provider == "claude_cli":
        stripped = output.strip()
        if stripped.startswith("{"):
            try:
                data = json.loads(stripped)
            except ValueError:
                data = None
            if isinstance(data, dict) and isinstance(data.get("loggedIn"), bool):
                return data["loggedIn"]
    if any(marker in lowered for marker in (
        "not logged in",
        "logged out",
        "login required",
        "unauthenticated",
        "no auth",
        "未登录",
        "没登录",
    )):
        return False
    if returncode != 0:
        return False
    if any(marker in lowered for marker in (
        "logged in",
        "authenticated",
        "已登录",
    )):
        return True
    return True


def probe_cli_statuses() -> list[CliAvailability]:
    """Return local, network-free status cards for Codex and Claude Code."""
    return [_probe_one_cli(provider) for provider in SUPPORTED_ACTIVE_PROVIDERS]


def ensure_provider_ready(provider: object) -> str:
    """Validate provider name and confirm its local CLI is installed and logged in."""
    canonical = normalize_provider(provider)
    status = _probe_one_cli(canonical)
    if not status["available"]:
        raise ActiveModelError("provider_unavailable", f"{status['label']}：{status['statusText']}。{status['help']}")
    return canonical


class ActiveModelStore:
    """Thin wrapper binding active-model persistence to one Studio settings directory."""

    def __init__(self, settings_dir: Path | str) -> None:
        self.settings_dir = Path(settings_dir).expanduser().resolve()

    def load(self) -> ModelChoice:
        return read_choice(self.settings_dir)

    def save(self, provider: object, *, expected_revision: int | None = None) -> ModelChoice:
        canonical = ensure_provider_ready(provider)
        return save_choice(self.settings_dir, canonical, expected_revision=expected_revision)

    def snapshot(self) -> ModelSnapshot:
        return {
            "activeModel": self.load(),
            "options": probe_cli_statuses(),
        }


__all__ = [
    "ACTIVE_MODEL_FILENAME",
    "ACTIVE_MODEL_SCHEMA_VERSION",
    "ActiveModelError",
    "ActiveModelStore",
    "DEFAULT_ACTIVE_PROVIDER",
    "PROVIDER_LABELS",
    "SUPPORTED_ACTIVE_PROVIDERS",
    "ensure_provider_ready",
    "normalize_provider",
    "probe_cli_statuses",
    "provider_label",
    "read_choice",
    "save_choice",
]
