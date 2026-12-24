#!/usr/bin/env python3
"""Strict local runner for Mac OpenClaw Content OS tasks.

The runner intentionally accepts only known task types and maps each action to
fixed local scripts. It never executes commands from a task file.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

# Re-enter the fixed runtime before importing its third-party dependencies.
if __name__ == "__main__":
    from runtime_paths import runtime_dir, runtime_python

    if Path(sys.prefix).resolve() != runtime_dir(SCRIPT_DIR.parent).resolve():
        fixed_python = str(runtime_python(SCRIPT_DIR.parent))
        try:
            os.execv(fixed_python, [fixed_python, str(Path(__file__).resolve()), *sys.argv[1:]])
        except OSError as exc:
            raise SystemExit("本机运行环境无法启动。") from exc

import yaml

from atomic_write import atomic_write_text
from llm import (
    DEFAULT_CREATIVE_PROVIDER,
    REQUIRED_CREATIVE_MODEL,
    REQUIRED_CREATIVE_REASONING,
    load_markdown_frontmatter,
)
from media import analysis_dir, manifest_path as _manifest_path, read_yaml_mapping, write_yaml_atomic
from bridge.queue_identity import RESULT_OUTBOX, TASK_INBOX, VOLATILE_TASK_FIELDS
from validate_content_os_task import (
    ValidationError,
    load_yaml as load_validator_yaml,
    request_fingerprint,
    validate_task,
    write_blocked_result,
)


if __package__ and "." in __package__:
    from ..constants import (
        BACKEND_TASK_TYPES,
        CAPABILITIES,
        CONTENT_OS_SPEC_VERSION,
        REQUIRED_ACTIONS,
        WORKSPACE_ROOT,
        DEFAULT_VAULT_ROOT,
        OTIO_KDENLIVE_PYTHON,
    )
else:
    from constants import (
        BACKEND_TASK_TYPES,
        CAPABILITIES,
        CONTENT_OS_SPEC_VERSION,
        REQUIRED_ACTIONS,
        WORKSPACE_ROOT,
        DEFAULT_VAULT_ROOT,
        OTIO_KDENLIVE_PYTHON,
    )
REQUIRED_CREATIVE_PROVIDER = DEFAULT_CREATIVE_PROVIDER


class RunnerError(Exception):
    """Raised when the runner cannot safely execute a task."""


class _RuntimeUnavailable(RunnerError):
    """The selected runtime cannot start. Never retry with a different backend."""


def task_identity(task: dict[str, Any]) -> dict[str, Any]:
    """Return the immutable identity that every Mac result must echo.

    Cloud verifies this tuple before accepting any evidence.  Keeping it in one
    helper prevents a new result writer from accidentally omitting revision or
    backend and thereby becoming impossible to reconcile safely.
    """

    identity = {
        "spec_version": CONTENT_OS_SPEC_VERSION,
        "doc_type": "mac_result",
        "task_id": task["task_id"],
        "task_type": task["task_type"],
        "completed_by": "mac_openclaw",
        "project_id": task["project_id"],
        "project_revision": task["project_revision"],
        "change_request_id": task.get("change_request_id") or None,
        "editor_backend": task["editor_backend"],
        "idempotency_key": str(task.get("idempotency_key") or task["task_id"]),
        "request_fingerprint": request_fingerprint(task),
    }
    tenant_id = task.get("tenant_id")
    if isinstance(tenant_id, str) and tenant_id.strip():
        identity["tenant_id"] = tenant_id.strip()
    return identity


def script_path(name: str) -> str:
    return str(SCRIPT_DIR / name)


@dataclass(frozen=True)
class RunnerConfig:
    vault_root: Path
    workspace_root: Path

    @property
    def task_inbox(self) -> Path:
        return self.vault_root / TASK_INBOX

    @property
    def result_outbox(self) -> Path:
        return self.vault_root / RESULT_OUTBOX

    @property
    def capabilities_path(self) -> Path:
        return self.vault_root / CAPABILITIES


def load_yaml(path: Path) -> dict[str, Any]:
    return read_yaml_mapping(path, error=RunnerError)


def write_yaml(path: Path, data: dict[str, Any]) -> None:
    write_yaml_atomic(path, data)


def vault_abs(config: RunnerConfig, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        raise RunnerError(f"Obsidian task path must be vault-relative: {value}")
    return config.vault_root / path


def vault_rel(config: RunnerConfig, path: Path) -> str:
    resolved = path.expanduser().resolve()
    try:
        return str(resolved.relative_to(config.vault_root.resolve()))
    except ValueError:
        return str(resolved)


def run_command(args: list[str], cwd: Path = SCRIPT_DIR.parent) -> subprocess.CompletedProcess[str]:
    print(f"+ {shlex.join(args)}")
    try:
        result = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
    except OSError as exc:
        raise _RuntimeUnavailable("无法启动本机任务。") from exc
    if result.stdout.strip():
        print(result.stdout.rstrip())
    if result.stderr.strip():
        print(result.stderr.rstrip(), file=sys.stderr)
    if result.returncode != 0:
        raise RunnerError(f"command failed ({result.returncode}): {shlex.join(args)}")
    return result


def otio_kdenlive_python() -> str:
    """Return the sole approved interpreter for the optional OTIO backend.

    The regular Mac Runner interpreter intentionally stays independent from
    OpenTimelineIO.  This avoids an accidental global-package dependency and,
    more importantly, makes a missing OTIO environment a visible blocked task
    instead of silently invoking another editor adapter or the system Python.
    """

    if not OTIO_KDENLIVE_PYTHON.is_file() or not os.access(OTIO_KDENLIVE_PYTHON, os.X_OK):
        raise _RuntimeUnavailable("otio_kdenlive runtime is unavailable; no fallback backend will be used")
    try:
        probe = subprocess.run(
            [str(OTIO_KDENLIVE_PYTHON), "-c", "import opentimelineio; print(opentimelineio.__version__)"],
            capture_output=True, text=True, check=False, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _RuntimeUnavailable("无法检查时间线运行环境。") from exc
    try:
        probe.check_returncode()
    except subprocess.CalledProcessError as exc:
        raise _RuntimeUnavailable("时间线组件未安装或无法加载。") from exc
    return str(OTIO_KDENLIVE_PYTHON)


def write_execution_blocked_result(
    path: Path, task: dict[str, Any], reason: str, *, blocked_reason: str = "execution_contract_failed",
) -> None:
    result = {
        "spec_version": CONTENT_OS_SPEC_VERSION,
        "doc_type": "mac_result",
        "task_id": task.get("task_id", "unknown_task"),
        "task_type": task.get("task_type", "unknown_task_type"),
        "completed_by": "mac_openclaw",
        "status": "blocked",
        "blocked_reason": blocked_reason,
        "detail": reason,
        "project_id": task.get("project_id"),
        "project_revision": task.get("project_revision"),
        "change_request_id": task.get("change_request_id") or None,
        "editor_backend": task.get("editor_backend"),
        "idea_id": task.get("idea_id"),
        "generation_provider_required": REQUIRED_CREATIVE_PROVIDER if task.get("task_type") == "local_material_match" else None,
        "generation_model_required": REQUIRED_CREATIVE_MODEL if task.get("task_type") == "local_material_match" else None,
        "generation_reasoning_required": REQUIRED_CREATIVE_REASONING if task.get("task_type") == "local_material_match" else None,
        "fallback_used": False,
        "idempotency_key": str(task.get("idempotency_key") or task.get("task_id") or ""),
        "request_fingerprint": request_fingerprint(task) if isinstance(task, dict) else "",
    }
    tenant_id = task.get("tenant_id")
    if isinstance(tenant_id, str) and tenant_id.strip():
        result["tenant_id"] = tenant_id.strip()
    write_yaml(path, result)


def task_files(config: RunnerConfig) -> list[Path]:
    if not config.task_inbox.exists():
        return []
    return sorted(config.task_inbox.glob("*.yaml"))


def result_path_for(config: RunnerConfig, task_path: Path, task: dict[str, Any]) -> Path:
    name = task_path.name
    if name.startswith("task_"):
        result_name = "result_" + name[len("task_") :]
    else:
        result_name = f"result_{task.get('task_id', 'unknown')}_{task.get('task_type', 'unknown')}.yaml"
    return config.result_outbox / result_name


def resolve_task_ref(config: RunnerConfig, ref: str) -> Path:
    candidate = Path(ref).expanduser()
    if candidate.exists():
        return candidate.resolve()

    matches: list[Path] = []
    for path in task_files(config):
        try:
            task = load_yaml(path)
        except RunnerError:
            continue
        task_id = str(task.get("task_id", ""))
        if ref in {task_id, path.stem, path.name}:
            matches.append(path)
        elif ref and ref in task_id:
            matches.append(path)

    if not matches:
        raise RunnerError(f"task not found: {ref}")
    if len(matches) > 1:
        names = ", ".join(path.name for path in matches)
        raise RunnerError(f"task reference is ambiguous: {ref} -> {names}")
    return matches[0]


def validate_required_actions(task: dict[str, Any], canonical_actions: list[str]) -> None:
    task_type = str(task.get("task_type", ""))
    required = REQUIRED_ACTIONS.get(task_type)
    if required is None:
        raise RunnerError(f"unsupported task_type for Mac runner: {task_type}")
    missing = [action for action in required if action not in canonical_actions]
    if missing:
        raise RunnerError(f"task missing required allowed_actions for {task_type}: {', '.join(missing)}")
    unexpected = [action for action in canonical_actions if action not in required]
    if unexpected:
        raise RunnerError(f"task has disallowed actions for {task_type}: {', '.join(unexpected)}")


def validate_or_block(config: RunnerConfig, task_path: Path) -> tuple[dict[str, Any], Path, list[str]]:
    try:
        task = load_validator_yaml(task_path)
    except ValidationError as exc:
        raise RunnerError(str(exc)) from exc

    result_path = result_path_for(config, task_path, task)
    try:
        capabilities = load_validator_yaml(config.capabilities_path)
        summary = validate_task(task, capabilities, config.vault_root.resolve())
        canonical_actions = list(summary["canonical_actions"])
        validate_required_actions(task, canonical_actions)
    except (ValidationError, RunnerError) as exc:
        write_blocked_result(result_path, task, str(exc))
        try:
            blocked = load_validator_yaml(result_path)
            blocked["idempotency_key"] = str(task.get("idempotency_key") or task.get("task_id") or "")
            blocked["request_fingerprint"] = request_fingerprint(task)
            write_yaml(result_path, blocked)
        except (ValidationError, OSError):
            pass
        raise RunnerError(f"task blocked, result written to {result_path}: {exc}") from exc
    return task, result_path, canonical_actions


def expected_output(config: RunnerConfig, task: dict[str, Any], filename: str) -> Path:
    for raw in task.get("expected_outputs") or []:
        if Path(str(raw)).name == filename:
            return vault_abs(config, str(raw))
    raise RunnerError(f"expected output not declared: {filename}")


def input_path(config: RunnerConfig, task: dict[str, Any], key: str) -> Path:
    inputs = task.get("inputs")
    if not isinstance(inputs, dict) or key not in inputs:
        raise RunnerError(f"missing task input: {key}")
    return vault_abs(config, str(inputs[key]))


def input_file_path(config: RunnerConfig, task: dict[str, Any], key: str) -> Path:
    inputs = task.get("inputs")
    if not isinstance(inputs, dict) or key not in inputs:
        raise RunnerError(f"missing task input: {key}")
    raw = str(inputs[key]).strip()
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (config.vault_root / path).resolve()


def optional_input_file_path(config: RunnerConfig, task: dict[str, Any], key: str) -> Path | None:
    inputs = task.get("inputs")
    if not isinstance(inputs, dict) or key not in inputs:
        return None
    value = inputs.get(key)
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (config.vault_root / path).resolve()


def optional_input_file_list(config: RunnerConfig, task: dict[str, Any], key: str) -> list[Path]:
    inputs = task.get("inputs")
    if not isinstance(inputs, dict):
        return []
    values = inputs.get(key)
    if values is None:
        return []
    if not isinstance(values, list):
        raise RunnerError(f"inputs.{key} must be a list")
    paths = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise RunnerError(f"inputs.{key} entries must be non-empty strings")
        path = Path(value).expanduser()
        paths.append(path.resolve() if path.is_absolute() else (config.vault_root / path).resolve())
    return paths


def output_review_bgm_review_dir(config: RunnerConfig, task: dict[str, Any]) -> Path | None:
    """Resolve an optional BGM review directory without accepting a stale path."""

    inputs = task.get("inputs")
    if not isinstance(inputs, dict) or "bgm_review_dir" not in inputs:
        return None
    value = inputs.get("bgm_review_dir")
    if not isinstance(value, str) or not value.strip():
        raise RunnerError("inputs.bgm_review_dir must be a non-empty directory path when provided")
    path = Path(value).expanduser()
    resolved = path.resolve() if path.is_absolute() else (config.vault_root / path).resolve()
    if not resolved.is_dir():
        raise RunnerError(f"inputs.bgm_review_dir is unavailable: {resolved}")
    return resolved


def project_package_dir(config: RunnerConfig, task: dict[str, Any]) -> Path:
    project_id = str(task.get("project_id") or "").strip()
    if not project_id:
        raise RunnerError("task.project_id is required")
    path = config.vault_root / "08_内容项目" / project_id
    if not path.exists() or not path.is_dir():
        raise RunnerError(f"Content OS project package does not exist: {path}")
    return path


def project_standard_file(config: RunnerConfig, task: dict[str, Any], filename: str) -> Path:
    path = project_package_dir(config, task) / filename
    if not path.exists() or path.stat().st_size == 0:
        raise RunnerError(f"required project package file missing or empty: {path}")
    return path


def content_os_link_input(config: RunnerConfig, task: dict[str, Any]) -> Path | None:
    inputs = task.get("inputs")
    if not isinstance(inputs, dict):
        return None
    value = inputs.get("content_os_link_path")
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (config.vault_root / path).resolve()


def validate_content_os_link(config: RunnerConfig, task: dict[str, Any], project_dir: Path) -> Path | None:
    path = content_os_link_input(config, task)
    if path is None:
        return None
    data = load_yaml(path)
    if data.get("doc_type") != "content_os_link":
        raise RunnerError(f"content_os_link_path must point to doc_type=content_os_link: {path}")
    obsidian = data.get("obsidian")
    if not isinstance(obsidian, dict):
        raise RunnerError(f"content_os_link.obsidian must be a mapping: {path}")
    if str(obsidian.get("project_id") or "") != str(task.get("project_id") or ""):
        raise RunnerError("content_os_link project_id does not match task.project_id")
    validation = data.get("validation")
    if not isinstance(validation, dict):
        raise RunnerError(f"content_os_link.validation must be a mapping: {path}")
    if validation.get("missing_required_files"):
        raise RunnerError(f"content_os_link still has missing required files: {path}")
    batch = data.get("batch")
    if not isinstance(batch, dict):
        raise RunnerError(f"content_os_link.batch must be a mapping: {path}")
    resolved_project = str(batch.get("target_project_resolved") or "").strip()
    if resolved_project and Path(resolved_project).expanduser().resolve() != project_dir.resolve():
        raise RunnerError("content_os_link target_project_resolved does not match local project path")
    return path


def find_project_by_id(config: RunnerConfig, project_id: str) -> Path:
    index_path = config.workspace_root / "projects" / ".content-os-project-index.json"
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
        indexed = Path(str(index.get(project_id, ""))).expanduser()
        project_root = (config.workspace_root / "projects").resolve()
        if indexed.is_dir() and indexed.resolve() != project_root:
            indexed.resolve().relative_to(project_root)
            return indexed.resolve()
    except (OSError, ValueError, AttributeError):
        pass
    roots = [config.workspace_root / "projects"]
    matches: list[Path] = []
    for root in roots:
        if not root.exists() or not root.is_dir():
            continue
        for path in root.rglob(project_id):
            if path.is_dir():
                matches.append(path.resolve())
    unique = sorted({path for path in matches})
    if not unique:
        raise RunnerError(f"local project directory not found for project_id/local_project_hint: {project_id}")
    if len(unique) > 1:
        names = ", ".join(str(path) for path in unique)
        raise RunnerError(f"local project directory is ambiguous for {project_id}: {names}")
    try:
        index_path.parent.mkdir(parents=True, exist_ok=True)
        index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
        if not isinstance(index, dict):
            index = {}
        index[project_id] = str(unique[0])
        atomic_write_text(index_path, json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    return unique[0]


def local_project_path(config: RunnerConfig, task: dict[str, Any]) -> Path:
    inputs = task.get("inputs")
    if not isinstance(inputs, dict):
        raise RunnerError("task.inputs must be a mapping")
    value = str(inputs.get("local_project_path") or "").strip()
    if value:
        path = Path(value).expanduser()
        if not path.exists() or not path.is_dir():
            raise RunnerError(f"local_project_path does not exist: {path}")
        return path
    hint = str(inputs.get("local_project_hint") or task.get("project_id") or "").strip()
    if not hint:
        raise RunnerError("missing task input: local_project_path, local_project_hint, or project_id")
    return find_project_by_id(config, hint)


def require_nonempty(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        raise RunnerError(f"required output missing or empty: {path}")


def require_json(path: Path) -> None:
    require_nonempty(path)
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise RunnerError(f"JSON root must be an object: {path}")


def write_local_assets(path: Path, task: dict[str, Any], project_dir: Path, edl_path: Path) -> None:
    candidates: list[dict[str, str]] = []
    if edl_path.exists():
        with edl_path.open("r", encoding="utf-8") as handle:
            edl = json.load(handle)
        for clip in edl.get("clips") or []:
            if not isinstance(clip, dict):
                continue
            files = clip.get("candidate_files") or []
            first = str(files[0]) if files else ""
            candidates.append(
                {
                    "file": first,
                    "purpose": str(clip.get("purpose", "")),
                    "note": str(clip.get("edit_note", "")),
                }
            )

    rows = "\n".join(
        f"| {item['file']} | {item['purpose']} | {item['note']} |" for item in candidates if item["file"]
    )
    if not rows:
        rows = "|  | 待人工确认 | EDL 未提供候选素材 |"

    text = f"""---
spec_version: content_os_v0.2
doc_type: local_assets
project_id: {task.get("project_id", "")}
idea_id: {task.get("idea_id", "")}
project_revision: {task.get("project_revision", "")}
change_request_id: {task.get("change_request_id") or ""}
editor_backend: {task.get("editor_backend", "")}
writer_agent: mac_openclaw
owner_agent: mac_openclaw
status: local_assets_recorded
---

# 本地项目路径

```text
{project_dir}
```

# AI 分析文件

```text
ai-analysis/media-manifest.json
ai-analysis/keyframes/
ai-analysis/prompts/
ai-analysis/summaries/
ai-analysis/project-overview.md
```

# 剪辑工程区

```text
draft-project/
```

# 输出区

```text
output/V1
output/V2
output/Final
```

# WorkCache

```text
work-cache/
```

# 本次建议进入剪辑的素材

| 素材 | 用途 | 备注 |
|---|---|---|
{rows}
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, text, encoding="utf-8")


def _action_script(action: str) -> str:
    """Only canonical actions select scripts, never paths supplied by a task."""
    if action in {"write_local_assets", "apply_confirmed_revision"}:
        return str(Path(__file__).resolve())
    if action in {"generate_edit_handoff_pack", "validate_edit_handoff_pack"}:
        return script_path("edit_backends/handoff_pack.py")
    if action in {"generate_otio_timeline", "create_kdenlive_timeline", "validate_kdenlive_timeline"}:
        return script_path("edit_backends/editors/otio_kdenlive.py")
    if action == "analyze_project":
        return script_path("run_analyze_project.sh")
    if action in {"match_materials_to_brief", "generate_storyboard_edl", "generate_ai_edit_log", "review_output_video"}:
        return script_path(f"creative/{action}.py")
    raise RunnerError("无法识别本机任务。")


def _check_entries(task_type: str) -> None:
    if not stat.S_ISREG(OTIO_KDENLIVE_PYTHON.stat().st_mode) or not os.access(OTIO_KDENLIVE_PYTHON, os.X_OK):
        raise PermissionError("本机运行环境无法启动。")
    paths = {_action_script(action) for action in REQUIRED_ACTIONS[task_type]}
    paths.add(script_path("check_runtime_contract.sh"))
    for path in paths:
        with Path(path).open("rb") as entry:
            if not entry.read(1):
                raise OSError("任务程序为空。")


def runner_checks() -> list[dict[str, str | None]]:
    """Project the six entry checks for Studio without running any editing action."""
    labels = {
        "local_material_match": "匹配素材",
        "generate_edit_handoff_pack": "生成剪辑交接包",
        "generate_otio_kdenlive_timeline": "生成可编辑时间线",
        "revise_local_edit_artifacts": "按已确认的要求修改",
        "generate_ai_edit_log": "生成剪辑记录",
        "local_output_review": "复核成片",
    }
    checks = []
    for task_type, label in labels.items():
        try:
            _check_entries(task_type)
            if task_type == "generate_otio_kdenlive_timeline":
                otio_kdenlive_python()
        except FileNotFoundError:
            status, detail = "unavailable", "缺少运行文件"
        except OSError:
            status, detail = "error", "无法读取运行文件"
        except RunnerError:
            status, detail = "error", "运行环境检查失败"
        else:
            status, detail = "ready", "已就绪"
        checks.append(dict(id=task_type, status=status, summary=f"{label} · {detail}", repair=None))
    return checks


def run_runtime_check(skip: bool, task_type: str) -> None:
    if skip:
        return
    command = ["env", f"PYTHON_BIN={OTIO_KDENLIVE_PYTHON}", "bash", script_path("check_runtime_contract.sh")]
    if task_type != "generate_otio_kdenlive_timeline":
        command.append("--skip-package-pins")
    run_command(command)


def _preflight(task: dict[str, Any], skip_runtime_check: bool) -> None:
    kind = task["task_type"]
    if kind == "revise_local_edit_artifacts":
        # A revision must pass the same gate as its already selected backend.
        by_backend = {backend: name for name, backend in BACKEND_TASK_TYPES.items()}
        if task["editor_backend"] not in by_backend:
            raise RunnerError("本次修改指定的剪辑方式不受支持。")
        kind = by_backend[task["editor_backend"]]
    try:
        _check_entries(kind)
        run_runtime_check(skip_runtime_check, kind)
    except FileNotFoundError as exc:
        raise _RuntimeUnavailable("缺少本机运行文件。") from exc
    except OSError as exc:
        raise _RuntimeUnavailable("无法读取本机运行文件。") from exc
    except RunnerError as exc:
        raise _RuntimeUnavailable("本机运行环境检查失败。") from exc


def local_material_match_result(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    tools_used: dict[str, str],
    project_dir: Path,
    content_os_link: Path | None,
) -> None:
    report = expected_output(config, task, "03_material_match_report.md")
    storyboard = expected_output(config, task, "05_storyboard.md")
    edl = expected_output(config, task, "06_edit_decision_list.json")
    local_assets = expected_output(config, task, "08_local_assets.md")
    source_script = project_standard_file(config, task, "04_script.md")
    for path in [report, storyboard, local_assets]:
        require_nonempty(path)
    require_json(edl)
    edl_data = json.loads(edl.read_text(encoding="utf-8"))
    if not edl_data.get("source_script_used"):
        raise RunnerError("EDL must declare source_script_used: true")
    if edl_data.get("generation_model") != REQUIRED_CREATIVE_MODEL:
        raise RunnerError(f"EDL generation_model must be {REQUIRED_CREATIVE_MODEL}")
    if edl_data.get("generation_reasoning") != REQUIRED_CREATIVE_REASONING:
        raise RunnerError(f"EDL generation_reasoning must be {REQUIRED_CREATIVE_REASONING}")

    result = {
        **task_identity(task),
        "status": "done",
        "idea_id": task["idea_id"],
        "outputs": {
            "material_match_report": vault_rel(config, report),
            "storyboard": vault_rel(config, storyboard),
            "edit_decision_list": vault_rel(config, edl),
            "local_assets": vault_rel(config, local_assets),
        },
        "local_outputs": {
            "local_project_path": str(project_dir),
            "content_os_link": str(content_os_link) if content_os_link else "",
            "media_manifest": str(_manifest_path(project_dir)),
        },
        "source_script": vault_rel(config, source_script),
        "source_script_used": True,
        "generation_provider": REQUIRED_CREATIVE_PROVIDER,
        "generation_model": REQUIRED_CREATIVE_MODEL,
        "generation_reasoning": REQUIRED_CREATIVE_REASONING,
        "fallback_used": False,
        "tools_used": tools_used,
        "validation": {
            "material_match_report_nonempty": True,
            "storyboard_nonempty": True,
            "edl_json_parse_passed": True,
            "local_assets_nonempty": True,
            "source_script_used": True,
            "required_model_used": True,
            "content_os_link_validated": bool(content_os_link),
        },
        "notes": [
            "Mac Runner executed only whitelisted actions.",
            "Cloud OpenClaw must continue from Mac-written outputs and result YAML, not inferred Mac directories.",
            "This result does not advance the project stage; Cloud verifies evidence before changing the project overview.",
        ],
    }
    write_yaml(result_path, result)


def run_local_material_match(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    execute: bool,
    skip_analyze: bool,
) -> None:
    project_dir = local_project_path(config, task)
    content_os_link = validate_content_os_link(config, task, project_dir)
    brief = optional_input_file_path(config, task, "project_brief_path") or project_standard_file(config, task, "02_project_brief.md")
    script = project_standard_file(config, task, "04_script.md")
    report = expected_output(config, task, "03_material_match_report.md")
    storyboard = expected_output(config, task, "05_storyboard.md")
    edl = expected_output(config, task, "06_edit_decision_list.json")
    local_assets = expected_output(config, task, "08_local_assets.md")
    tools_used: dict[str, str] = {}

    if execute:
        if skip_analyze:
            manifest = _manifest_path(project_dir)
            if not manifest.exists() or manifest.stat().st_size == 0:
                raise RunnerError(f"--skip-analyze requires existing media manifest: {manifest}")
            tools_used["analyze_project"] = "skipped_existing_media_manifest"
        else:
            run_command(
                [
                    "bash",
                    _action_script("analyze_project"),
                    str(project_dir),
                    "--audio",
                    "--transcript-provider",
                    task.get("transcript_provider", "dashscope"),
                    "--model",
                    REQUIRED_CREATIVE_MODEL,
                    "--reasoning",
                    REQUIRED_CREATIVE_REASONING,
                ]
            )
            tools_used["analyze_project"] = _action_script("analyze_project")

        run_command(
            [
                str(OTIO_KDENLIVE_PYTHON),
                _action_script("match_materials_to_brief"),
                str(project_dir),
                "--brief",
                str(brief),
                "--output",
                str(report),
                "--script",
                str(script),
                "--model",
                REQUIRED_CREATIVE_MODEL,
                "--reasoning",
                REQUIRED_CREATIVE_REASONING,
            ]
        )
        tools_used["match_materials_to_brief"] = _action_script("match_materials_to_brief")

        run_command(
            [
                str(OTIO_KDENLIVE_PYTHON),
                _action_script("generate_storyboard_edl"),
                str(project_dir),
                "--brief",
                str(brief),
                "--material-report",
                str(report),
                "--storyboard-output",
                str(storyboard),
                "--edl-output",
                str(edl),
                "--script",
                str(script),
                "--model",
                REQUIRED_CREATIVE_MODEL,
                "--reasoning",
                REQUIRED_CREATIVE_REASONING,
            ]
        )
        tools_used["generate_storyboard_edl"] = _action_script("generate_storyboard_edl")

        write_local_assets(local_assets, task, project_dir, edl)
        tools_used["write_local_assets"] = _action_script("write_local_assets")
    else:
        tools_used["write_result"] = "existing_outputs"

    local_material_match_result(config, task, result_path, tools_used, project_dir, content_os_link)


def ai_edit_log_result(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    tools_used: dict[str, str],
) -> None:
    edit_log = expected_output(config, task, "07_edit_log.md")
    require_nonempty(edit_log)
    text = edit_log.read_text(encoding="utf-8")
    frontmatter = load_markdown_frontmatter(edit_log, error=RunnerError)
    if frontmatter.get("doc_type") != "edit_log":
        raise RunnerError("07_edit_log.md must declare doc_type: edit_log")
    if frontmatter.get("generation_model") != REQUIRED_CREATIVE_MODEL:
        raise RunnerError(f"07_edit_log.md must declare generation_model: {REQUIRED_CREATIVE_MODEL}")
    if frontmatter.get("generation_reasoning") != REQUIRED_CREATIVE_REASONING:
        raise RunnerError("07_edit_log.md must declare generation_reasoning: xhigh")

    result = {
        **task_identity(task),
        "status": "done",
        "idea_id": task["idea_id"],
        "outputs": {
            "edit_log": vault_rel(config, edit_log),
        },
        "generation_provider": REQUIRED_CREATIVE_PROVIDER,
        "generation_model": REQUIRED_CREATIVE_MODEL,
        "generation_reasoning": REQUIRED_CREATIVE_REASONING,
        "fallback_used": False,
        "tools_used": tools_used,
        "validation": {
            "edit_log_nonempty": True,
            "doc_type_edit_log": True,
            "required_model_used": True,
            "separates_confirmed_and_inferred_changes": "# AI 推断修改" in text and "# 已确认人工修改" in text,
        },
        "notes": [
            "This edit log is generated from Content OS artifacts unless a human-confirmed note or exported video is provided.",
            "AI-inferred edits must be human-confirmed before they are treated as facts.",
            "This result does not advance the project stage.",
        ],
    }
    write_yaml(result_path, result)


def output_review_expected_report(config: RunnerConfig, task: dict[str, Any]) -> Path:
    for raw in task.get("expected_outputs") or []:
        path = vault_abs(config, str(raw))
        if path.name.endswith("_output_review.md") or path.name == f"{task['project_id']}_output_review.md":
            return path
    raise RunnerError("expected output not declared: *_output_review.md")


def output_review_result(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    local_result_path: Path,
    tools_used: dict[str, str],
) -> None:
    summary = load_yaml(local_result_path)
    report = Path(str(summary.get("report_path", "")))
    if not report.is_absolute():
        report = config.vault_root / report
    metrics = Path(str(summary.get("metrics_path", "")))
    contact_sheet = str(summary.get("contact_sheet_path", ""))
    scene_sheet = str(summary.get("scene_change_sheet_path", ""))
    if not metrics.is_absolute():
        metrics = local_project_path(config, task) / metrics
    require_nonempty(report)
    require_json(metrics)
    result = {
        **task_identity(task),
        "schema_version": "output_review_result.v1",
        "status": "done" if summary.get("task_status") == "success" else summary.get("task_status", "blocked"),
        "idea_id": task["idea_id"],
        "task_status": summary.get("task_status", "unknown"),
        "technical_status": summary.get("technical_status", "unknown"),
        "preferred_version": summary.get("preferred_version", "current"),
        "current_brief_fit": summary.get("current_brief_fit", "unknown"),
        "brief_fit_method": summary.get("brief_fit_method", "metadata_only"),
        "brief_fit_confidence": summary.get("brief_fit_confidence", "low"),
        "review_capability_status": summary.get("review_capability_status") or {},
        "recommendation": summary.get("recommendation", "small_fix"),
        "publish_as_final": bool(summary.get("publish_as_final")),
        "human_decision_required": bool(summary.get("human_decision_required", True)),
        "reason": summary.get("reason", ""),
        "next_owner": summary.get("next_owner", "human_editor"),
        "risk_flags": summary.get("risk_flags") or [],
        "outputs": {
            "output-review": vault_rel(config, report),
        },
        "local_outputs": {
            "metrics": str(metrics),
            "contact_sheet": contact_sheet,
            "scene_change_sheet": scene_sheet,
        },
        "tools_used": tools_used,
        "validation": {
            "output_review_nonempty": True,
            "metrics_json_parse_passed": True,
            "result_yaml_parse_passed": True,
            "human_final_ready_confirmation_required": True,
        },
        "notes": [
            "Mac runner generated local output-review evidence only.",
            "Final selection and project-stage changes remain human decisions.",
        ],
    }
    write_yaml(result_path, result)


def backend_source_files(config: RunnerConfig, task: dict[str, Any]) -> tuple[Path, Path]:
    """Resolve the two source artifacts shared by both editor backends."""

    project_dir = project_package_dir(config, task)
    edl = optional_input_file_path(config, task, "edl_path") or project_standard_file(
        config, task, "06_edit_decision_list.json"
    )
    storyboard = optional_input_file_path(config, task, "storyboard_path") or project_standard_file(
        config, task, "05_storyboard.md"
    )
    return edl, storyboard


def backend_output_root(config: RunnerConfig, task: dict[str, Any]) -> Path:
    """Return the revision-scoped local handoff root without creating it."""

    return local_project_path(config, task) / "draft-project" / "edit-handoff"


def write_confirmed_revision_basis(config: RunnerConfig, task: dict[str, Any]) -> Path | None:
    """Persist a confirmed request so its selected backend can verify the basis."""

    if task.get("task_type") != "revise_local_edit_artifacts":
        return None
    change_request_id = str(task.get("change_request_id") or "").strip()
    if not change_request_id:
        raise RunnerError("revision task requires change_request_id")
    inputs = task.get("inputs")
    summary = inputs.get("change_summary") if isinstance(inputs, dict) else None
    if not isinstance(summary, dict):
        raise RunnerError("revision task requires inputs.change_summary")
    required = ("requested_location", "requested_change", "reason")
    if any(not isinstance(summary.get(key), str) or not summary[key].strip() for key in required):
        raise RunnerError("revision change_summary is incomplete")
    references = summary.get("references", [])
    if not isinstance(references, list) or any(not isinstance(item, str) for item in references):
        raise RunnerError("revision change_summary.references must be a text list")
    basis = {
        "spec_version": CONTENT_OS_SPEC_VERSION,
        "doc_type": "confirmed_revision_basis",
        "project_id": task["project_id"],
        "project_revision": task["project_revision"],
        "change_request_id": change_request_id,
        "editor_backend": task["editor_backend"],
        "change_summary": {
            "requested_location": summary["requested_location"].strip(),
            "requested_change": summary["requested_change"].strip(),
            "reason": summary["reason"].strip(),
            "urgency": str(summary.get("urgency") or "").strip(),
            "references": [item.strip() for item in references if item.strip()],
        },
    }
    path = (
        local_project_path(config, task)
        / "draft-project"
        / "revision_basis"
        / str(task["project_revision"])
        / f"{change_request_id}.json"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(basis, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)
    return path


def require_json_identity(path: Path, task: dict[str, Any], expected_doc_type: str) -> dict[str, Any]:
    require_json(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("spec_version") != CONTENT_OS_SPEC_VERSION:
        raise RunnerError(f"backend result must use {CONTENT_OS_SPEC_VERSION}: {path}")
    if data.get("doc_type") != expected_doc_type:
        raise RunnerError(f"backend result has wrong doc_type: {path}")
    for key in ("project_id", "project_revision", "editor_backend"):
        if data.get(key) != task.get(key):
            raise RunnerError(f"backend result identity mismatch for {key}: {path}")
    return data


def revision_invalidation(task: dict[str, Any]) -> dict[str, Any]:
    """Describe, but never delete, artifacts superseded by a confirmed revision."""

    if task.get("task_type") != "revise_local_edit_artifacts":
        return {}
    raw = (task.get("inputs") or {}).get("invalidated_artifacts")
    if raw is None:
        raw = ["05_storyboard.md", "06_edit_decision_list.json", "editor_backend_artifacts"]
    if not isinstance(raw, list) or not all(isinstance(item, str) and item.strip() for item in raw):
        raise RunnerError("inputs.invalidated_artifacts must be a non-empty text list when provided")
    revision = int(task["project_revision"])
    return {
        "superseded_revision": revision - 1,
        "superseded_artifacts": raw,
        "preserved_for_comparison": True,
    }


def write_handoff_pack_result(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    validation_path: Path,
    tools_used: dict[str, str],
) -> None:
    pack_dir = backend_output_root(config, task) / str(task["project_revision"])
    manifest = pack_dir / "manifest.json"
    clips_csv = pack_dir / "clips.csv"
    captions = pack_dir / "captions.srt"
    handoff_note = pack_dir / "剪辑交接说明.md"
    preview_note = pack_dir / "预览说明.md"
    manifest_data = require_json_identity(manifest, task, "edit_handoff_manifest")
    validation_data = require_json_identity(validation_path, task, "edit_handoff_validation")
    if validation_data.get("status") != "passed":
        raise RunnerError(f"handoff backend validation did not pass: {validation_path}")
    if manifest_data.get("editor_backend") != "handoff_pack":
        raise RunnerError("handoff manifest editor_backend must be handoff_pack")
    for path in (clips_csv, captions, handoff_note, preview_note):
        require_nonempty(path)
    revision_basis = manifest_data.get("inputs") if task.get("task_type") == "revise_local_edit_artifacts" else None
    if revision_basis is not None:
        revision_basis = next(
            (
                item
                for item in revision_basis
                if isinstance(item, dict) and item.get("role") == "confirmed_revision_basis"
            ),
            None,
        )
        if not isinstance(revision_basis, dict):
            raise RunnerError("revision handoff manifest must reference its confirmed revision basis")
    result = {
        **task_identity(task),
        "status": "done",
        "idea_id": task["idea_id"],
        "outputs": {
            "handoff_manifest": str(manifest),
            "handoff_clips": str(clips_csv),
            "handoff_captions": str(captions),
            "handoff_readme": str(handoff_note),
            "handoff_preview_note": str(preview_note),
            **({"revision_basis": str(revision_basis["path"])} if revision_basis is not None else {}),
        },
        "backend_result": manifest_data,
        "backend_validation": validation_data,
        "tools_used": tools_used,
        "fallback_used": False,
        "summary": {
            "completed": True,
            "human_next_step": "打开剪辑交接包并开始精剪",
        },
        "invalidation": revision_invalidation(task),
    }
    write_yaml(result_path, result)


def run_edit_handoff_pack(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    execute: bool,
    revision_basis: Path | None = None,
) -> None:
    edl, storyboard = backend_source_files(config, task)
    output_root = backend_output_root(config, task)
    pack_dir = output_root / str(task["project_revision"])
    generation_result = pack_dir / "handoff_generation.json"
    validation_result = pack_dir / "handoff_validation.json"
    materials = optional_input_file_path(config, task, "materials_path")
    tools_used: dict[str, str] = {}

    if execute:
        command = [
            str(OTIO_KDENLIVE_PYTHON),
            _action_script("generate_edit_handoff_pack"),
            "generate",
            "--project-id",
            str(task["project_id"]),
            "--project-revision",
            str(task["project_revision"]),
            "--edl",
            str(edl),
            "--storyboard",
            str(storyboard),
            "--output-root",
            str(output_root),
            "--result-output",
            str(generation_result),
        ]
        if materials:
            command.extend(["--materials", str(materials)])
        if revision_basis is not None:
            command.extend(["--revision-basis", str(revision_basis)])
        run_command(command)
        tools_used["generate_edit_handoff_pack"] = _action_script("generate_edit_handoff_pack")
        run_command(
            [
                str(OTIO_KDENLIVE_PYTHON),
                _action_script("validate_edit_handoff_pack"),
                "validate",
                "--manifest",
                str(pack_dir / "manifest.json"),
                "--result-output",
                str(validation_result),
            ]
        )
        tools_used["validate_edit_handoff_pack"] = _action_script("validate_edit_handoff_pack")
    else:
        tools_used["write_result"] = "existing_backend_outputs"
    write_handoff_pack_result(config, task, result_path, validation_result, tools_used)


def write_otio_kdenlive_result(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    validation_path: Path,
    tools_used: dict[str, str],
) -> None:
    pack_dir = backend_output_root(config, task) / str(task["project_revision"])
    otio = pack_dir / "timeline.otio"
    kdenlive = pack_dir / "timeline.kdenlive"
    handoff_note = pack_dir / "剪辑交接说明.md"
    validation = require_json_identity(validation_path, task, "otio_kdenlive_validation")
    manifest = require_json_identity(pack_dir / "manifest.json", task, "otio_kdenlive_handoff_manifest")
    if validation.get("status") != "passed":
        raise RunnerError(f"OTIO/Kdenlive backend validation did not pass: {validation_path}")
    for path in (otio, kdenlive, handoff_note):
        require_nonempty(path)
    revision_basis = manifest.get("revision_basis") if task.get("task_type") == "revise_local_edit_artifacts" else None
    if task.get("task_type") == "revise_local_edit_artifacts" and not isinstance(revision_basis, dict):
        raise RunnerError("revision OTIO manifest must reference its confirmed revision basis")
    result = {
        **task_identity(task),
        "status": "done",
        "idea_id": task["idea_id"],
        "outputs": {
            "otio_timeline": str(otio),
            "kdenlive_timeline": str(kdenlive),
            "timeline_validation": str(validation_path),
            "handoff_readme": str(handoff_note),
            **({"revision_basis": str(revision_basis["path"])} if isinstance(revision_basis, dict) else {}),
        },
        "backend_result": manifest,
        "backend_validation": validation,
        "tools_used": tools_used,
        "fallback_used": False,
        "summary": {
            "completed": True,
            "human_next_step": "在可编辑时间线中打开并继续精剪",
        },
        "invalidation": revision_invalidation(task),
    }
    write_yaml(result_path, result)


def run_otio_kdenlive_timeline(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    execute: bool,
    revision_basis: Path | None = None,
) -> None:
    edl, storyboard = backend_source_files(config, task)
    output_root = backend_output_root(config, task)
    pack_dir = output_root / str(task["project_revision"])
    otio = pack_dir / "timeline.otio"
    kdenlive = pack_dir / "timeline.kdenlive"
    otio_result = pack_dir / "otio_generation.json"
    kdenlive_result = pack_dir / "kdenlive_generation.json"
    validation_result = pack_dir / "timeline_validation.json"
    tools_used: dict[str, str] = {}

    if execute:
        script = _action_script("generate_otio_timeline")
        try:
            interpreter = otio_kdenlive_python()
        except _RuntimeUnavailable as exc:
            raise _RuntimeUnavailable("时间线运行环境不可用。") from exc
        run_command(
            [
                interpreter,
                script,
                "generate-otio",
                "--project-id",
                str(task["project_id"]),
                "--project-revision",
                str(task["project_revision"]),
                "--edl",
                str(edl),
                "--storyboard",
                str(storyboard),
                "--output-root",
                str(output_root),
                "--result-output",
                str(otio_result),
            ]
            + (["--revision-basis", str(revision_basis)] if revision_basis is not None else [])
        )
        tools_used["generate_otio_timeline"] = script
        run_command(
            [
                interpreter,
                script,
                "generate-kdenlive",
                "--otio",
                str(otio),
                "--project-id",
                str(task["project_id"]),
                "--project-revision",
                str(task["project_revision"]),
                "--output-root",
                str(output_root),
                "--result-output",
                str(kdenlive_result),
            ]
        )
        tools_used["create_kdenlive_timeline"] = script
        run_command(
            [
                interpreter,
                script,
                "validate",
                "--otio",
                str(otio),
                "--kdenlive",
                str(kdenlive),
                "--project-id",
                str(task["project_id"]),
                "--project-revision",
                str(task["project_revision"]),
                "--result-output",
                str(validation_result),
            ]
        )
        tools_used["validate_kdenlive_timeline"] = script
    else:
        tools_used["write_result"] = "existing_backend_outputs"
    write_otio_kdenlive_result(config, task, result_path, validation_result, tools_used)


def run_revision_task(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    execute: bool,
) -> None:
    """Regenerate only the already-selected backend for a confirmed change."""

    backend = str(task["editor_backend"])
    if backend not in {"handoff_pack", "otio_kdenlive"}:
        raise RunnerError(f"unsupported editor_backend with no fallback: {backend}")
    revision_basis = write_confirmed_revision_basis(config, task)
    if backend == "handoff_pack":
        run_edit_handoff_pack(config, task, result_path, execute, revision_basis)
        return
    if backend == "otio_kdenlive":
        run_otio_kdenlive_timeline(config, task, result_path, execute, revision_basis)
        return
    raise AssertionError(f"validated editor backend was not dispatched: {backend}")


def run_ai_edit_log(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    execute: bool,
    allow_replace_generated: bool,
) -> None:
    project_dir = project_package_dir(config, task)
    edit_log = expected_output(config, task, "07_edit_log.md")
    generation_dir = (
        local_project_path(config, task)
        / "draft-project"
        / "edit-handoff"
        / str(task["project_revision"])
        / "ai_edit_log"
        / str(task["task_id"])
    )
    prompt_output = generation_dir / "ai-edit-log-prompt.txt"
    tools_used: dict[str, str] = {}

    if execute:
        args = [
            str(OTIO_KDENLIVE_PYTHON),
            _action_script("generate_ai_edit_log"),
            "--project-package",
            str(project_dir),
            "--output",
            str(edit_log),
            "--model",
            REQUIRED_CREATIVE_MODEL,
            "--reasoning",
            REQUIRED_CREATIVE_REASONING,
            "--prompt-output",
            str(prompt_output),
        ]
        human_notes = optional_input_file_path(config, task, "human_notes_path")
        video = optional_input_file_path(config, task, "output_video_path")
        if human_notes and human_notes.exists():
            args.extend(["--human-notes", str(human_notes)])
        if video and video.exists():
            args.extend(["--video", str(video)])
        if allow_replace_generated:
            args.append("--allow-overwrite")
        run_command(args)
        tools_used["generate_ai_edit_log"] = _action_script("generate_ai_edit_log")
    else:
        tools_used["write_result"] = "existing_outputs"

    ai_edit_log_result(config, task, result_path, tools_used)


def run_output_review(
    config: RunnerConfig,
    task: dict[str, Any],
    result_path: Path,
    execute: bool,
) -> None:
    project_dir = local_project_path(config, task)
    report = output_review_expected_report(config, task)
    video = input_file_path(config, task, "output_video_path")
    compare_videos = optional_input_file_list(config, task, "compare_video_paths")
    brief = optional_input_file_path(config, task, "project_brief_path")
    script = optional_input_file_path(config, task, "script_path") or (project_package_dir(config, task) / "04_script.md")
    publish_pack = optional_input_file_path(config, task, "publish_pack_path") or (project_package_dir(config, task) / "09_publish_pack.md")
    bgm_review_dir = output_review_bgm_review_dir(config, task)
    generation_dir = analysis_dir(project_dir) / "output-review" / str(task["task_id"])
    metrics = generation_dir / "metrics.json"
    local_result = generation_dir / "output_review_result.yaml"
    tools_used: dict[str, str] = {}

    if execute:
        args = [
            str(OTIO_KDENLIVE_PYTHON),
            _action_script("review_output_video"),
            "--task-id",
            str(task["task_id"]),
            "--project-id",
            str(task["project_id"]),
            "--idea-id",
            str(task["idea_id"]),
            "--video",
            f"current={video}",
            "--output-root",
            str(generation_dir),
            "--report-output",
            str(report),
            "--metrics-output",
            str(metrics),
            "--result-output",
            str(local_result),
            "--artifact-base",
            str(project_dir),
        ]
        args.extend(["--project-root", str(project_dir)])
        if bgm_review_dir is not None:
            args.extend(["--bgm-review-dir", str(bgm_review_dir)])
        args.append("--rhythm-sync")
        args.append("--run-vlm-review")
        args.append("--require-production-capabilities")
        for index, compare in enumerate(compare_videos, start=1):
            args.extend(["--compare-video", f"compare_{index}={compare}"])
        if brief and brief.exists():
            args.extend(["--brief", str(brief)])
        if script.exists():
            args.extend(["--script", str(script)])
        if publish_pack.exists():
            args.extend(["--publish-pack", str(publish_pack)])
        run_command(args)
        tools_used["review_output_video"] = _action_script("review_output_video")
    else:
        tools_used["write_result"] = "existing_outputs"

    output_review_result(config, task, result_path, local_result, tools_used)


def run_task(
    config: RunnerConfig,
    task_ref: str,
    execute: bool,
    allow_replace_result: bool,
    allow_replace_generated: bool,
    skip_runtime_check: bool,
    skip_analyze: bool,
) -> Path:
    task_path = resolve_task_ref(config, task_ref)
    task, result_path, _canonical_actions = validate_or_block(config, task_path)
    if result_path.exists() and not allow_replace_result:
        try:
            previous = load_validator_yaml(result_path)
        except ValidationError as exc:
            raise RunnerError("无法读取已有结果。") from exc
        same_request = previous.get("request_fingerprint") == request_fingerprint(task)
        if previous.get("status") == "done" and same_request:
            if any(previous.get(key) != value for key, value in task_identity(task).items()):
                raise RunnerError("已有结果与本次任务不一致，无法复用。")
            print(f"result={result_path} (idempotent replay)")
            return result_path
        if previous.get("status") == "blocked" and (same_request or not previous.get("request_fingerprint")):
            result_path.unlink()
        else:
            raise RunnerError(f"result already exists; use --allow-replace-result to overwrite: {result_path}")
    task_type = str(task["task_type"])
    try:
        if execute:
            _preflight(task, skip_runtime_check)
        if task_type == "local_material_match":
            run_local_material_match(config, task, result_path, execute, skip_analyze)
        elif task_type == "generate_edit_handoff_pack":
            run_edit_handoff_pack(config, task, result_path, execute)
        elif task_type == "generate_otio_kdenlive_timeline":
            run_otio_kdenlive_timeline(config, task, result_path, execute)
        elif task_type == "revise_local_edit_artifacts":
            run_revision_task(config, task, result_path, execute)
        elif task_type == "generate_ai_edit_log":
            run_ai_edit_log(config, task, result_path, execute, allow_replace_generated)
        elif task_type == "local_output_review":
            run_output_review(config, task, result_path, execute)
        else:
            raise RunnerError(f"unsupported task_type: {task_type}")
    except _RuntimeUnavailable as exc:
        write_execution_blocked_result(result_path, task, str(exc), blocked_reason="runtime_unavailable")
        raise
    except RunnerError as exc:
        if execute:
            write_execution_blocked_result(result_path, task, str(exc))
        raise

    print(f"result={result_path}")
    return result_path


def list_tasks(config: RunnerConfig) -> None:
    rows: list[dict[str, Any]] = []
    for path in task_files(config):
        try:
            task = load_yaml(path)
            result_path = result_path_for(config, path, task)
            rows.append(
                {
                    "task_id": task.get("task_id", path.stem),
                    "task_type": task.get("task_type", ""),
                    "status": task.get("status", ""),
                    "project_id": task.get("project_id", ""),
                    "result_exists": result_path.exists(),
                    "file": str(path),
                }
            )
        except RunnerError as exc:
            rows.append({"task_id": path.stem, "task_type": "invalid_yaml", "status": str(exc), "file": str(path)})
    yaml.safe_dump(rows, sys.stdout, allow_unicode=True, sort_keys=False)


def validate_task_command(config: RunnerConfig, task_ref: str) -> None:
    task_path = resolve_task_ref(config, task_ref)
    task, result_path, canonical_actions = validate_or_block(config, task_path)
    summary = {
        "status": "valid",
        "task_id": task["task_id"],
        "task_type": task["task_type"],
        "project_id": task["project_id"],
        "canonical_actions": canonical_actions,
        "result_path": str(result_path),
        "result_exists": result_path.exists(),
    }
    yaml.safe_dump(summary, sys.stdout, allow_unicode=True, sort_keys=False)


def validate_project(config: RunnerConfig, project_id: str) -> None:
    project_dir = config.vault_root / "08_内容项目" / project_id
    files = [
        "00_项目总览.md",
        "01_idea_card.md",
        "02_project_brief.md",
        "03_material_match_report.md",
        "05_storyboard.md",
        "06_edit_decision_list.json",
        "08_local_assets.md",
    ]
    status = {
        "project_id": project_id,
        "project_dir": str(project_dir),
        "exists": project_dir.exists(),
        "files": {
            name: {
                "exists": (project_dir / name).exists(),
                "nonempty": (project_dir / name).exists() and (project_dir / name).stat().st_size > 0,
            }
            for name in files
        },
    }
    yaml.safe_dump(status, sys.stdout, allow_unicode=True, sort_keys=False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault-root", type=Path, default=DEFAULT_VAULT_ROOT)
    parser.add_argument("--workspace-root", type=Path, default=WORKSPACE_ROOT)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("list-tasks", help="List cloud-to-Mac ready tasks.")

    validate_parser = subparsers.add_parser("validate-task", help="Validate a task contract.")
    validate_parser.add_argument("task")

    run_parser = subparsers.add_parser("run-task", help="Validate and execute a task.")
    run_parser.add_argument("task")
    run_parser.add_argument("--allow-replace-result", action="store_true")
    run_parser.add_argument("--allow-replace-generated", action="store_true")
    run_parser.add_argument("--skip-runtime-check", action="store_true")
    run_parser.add_argument("--skip-analyze", action="store_true", help="Reuse existing ai-analysis/media-manifest.json")

    write_parser = subparsers.add_parser("write-result", help="Write a result from existing task outputs.")
    write_parser.add_argument("task")
    write_parser.add_argument("--allow-replace-result", action="store_true")

    project_parser = subparsers.add_parser("validate-project", help="Check a Content OS project package.")
    project_parser.add_argument("project_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = RunnerConfig(
        vault_root=args.vault_root.expanduser().resolve(),
        workspace_root=args.workspace_root.expanduser().resolve(),
    )

    try:
        if args.command == "list-tasks":
            list_tasks(config)
        elif args.command == "validate-task":
            validate_task_command(config, args.task)
        elif args.command == "run-task":
            run_task(
                config,
                args.task,
                execute=True,
                allow_replace_result=args.allow_replace_result,
                allow_replace_generated=args.allow_replace_generated,
                skip_runtime_check=args.skip_runtime_check,
                skip_analyze=args.skip_analyze,
            )
        elif args.command == "write-result":
            run_task(
                config,
                args.task,
                execute=False,
                allow_replace_result=args.allow_replace_result,
                allow_replace_generated=False,
                skip_runtime_check=True,
                skip_analyze=True,
            )
        elif args.command == "validate-project":
            validate_project(config, args.project_id)
        else:
            parser.error(f"unknown command: {args.command}")
    except RunnerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
