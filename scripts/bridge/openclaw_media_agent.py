#!/usr/bin/env python3
"""Thin bridge to the canonical MediaPilot outbound agent.

This module deliberately does not reimplement pairing, leasing, acknowledgement,
execution, result reporting, archive receipts or credential storage.  Those
state machines remain owned by the installed ``mediapilot`` package.  The
bridge only validates the frozen catalog contract and forwards safe commands.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import argparse
import json
from dataclasses import asdict
import subprocess
import sys
from pathlib import Path
from typing import Callable, Mapping, Sequence

from bridge.openclaw_product_contract import (
    ProductContractError,
    assert_compatible,
    compatibility,
    pipeline_id,
    safe_workspace_ref,
)


def _base_command() -> list[str]:
    return [sys.executable, "-m", "mediapilot.cli"]


def run_cli(args: Sequence[str], *, stdin_text: str | None = None) -> int:
    completed = subprocess.run(
        [*_base_command(), *args],
        input=stdin_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.stdout:
        print(completed.stdout.rstrip())
    if completed.stderr:
        print(completed.stderr.rstrip(), file=sys.stderr)
    return completed.returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    contract = commands.add_parser("contract", help="show compatibility with the frozen upstream catalog")
    contract.add_argument("--cloud", action="store_true", help="also require the current OS to be pairable upstream")

    pair = commands.add_parser("pair", help="pair through the canonical MediaPilot CLI")
    pair.add_argument("--base-url", required=True)
    pair.add_argument("--pair-code", required=True)
    pair.add_argument("--device-label", required=True)
    pair.add_argument("--workspace", required=True)
    pair.add_argument("--agent-dir")
    pair.add_argument("--local-endpoint", action="store_true")

    status = commands.add_parser("status", help="show redacted canonical agent state")
    status.add_argument("--agent-dir")

    once = commands.add_parser("once", help="run one canonical outbound agent cycle")
    once.add_argument("--workspace")
    once.add_argument("--agent-dir")
    once.add_argument("--local-endpoint", action="store_true")
    once.add_argument("--state-dir", type=Path, help="Studio state directory holding the CreativeProject store")
    once.add_argument("--live", action="store_true", help="Allow explicitly bound paid transcription")

    watch = commands.add_parser("watch", help="run the canonical outbound agent in the foreground")
    watch.add_argument("--workspace")
    watch.add_argument("--agent-dir")
    watch.add_argument("--interval", type=float, default=30.0)
    watch.add_argument("--local-endpoint", action="store_true")
    watch.add_argument("--state-dir", type=Path)
    watch.add_argument("--live", action="store_true")

    local_run = commands.add_parser("run", help="run one installed pipeline locally through the canonical runtime")
    local_run.add_argument("pipeline", help="allowed alias or canonical pipeline id")
    local_run.add_argument("--workspace", required=True)
    local_run.add_argument("--workspace-ref")
    local_run.add_argument("--descriptor-json")

    return parser


def _run_installed_agent(opts: argparse.Namespace, confirmation_provider: Callable[[Mapping], Mapping | None] | None) -> int:
    """Installed ``watch``/``once``: existing CLI state and credentials plus the Studio port.

    Pairing, polling, leases and server calls stay in the installed package. Only
    its two injection points are filled: the Studio selection/staging port and a
    runtime factory that reads each job's binding from the project it was staged to.
    """
    from threading import Event

    from bridge.mediapilot_port import _installed_agent
    from media_ops.first_cut_gate import FirstCutPending
    from media_ops.media_project_selection import DEFAULT_STATE_DIR
    from studio.project_store import ProjectStore

    store = ProjectStore(opts.state_dir or DEFAULT_STATE_DIR)
    agent, remote = _installed_agent(opts, store, confirmation_provider)
    try:
        if opts.command == "watch":
            interval = max(1.0, opts.interval)
            stop = Event()
            while not stop.is_set():
                try:
                    agent.run_forever(interval=interval)
                    break
                except FirstCutPending:
                    stop.wait(interval)
        else:
            try:
                agent.run_once()
            except FirstCutPending:
                print(json.dumps(asdict(agent.state()), ensure_ascii=False))
                return 0
        print(json.dumps(asdict(agent.state()), ensure_ascii=False))
        return 1 if agent.state().status == "blocked" else 0
    finally:
        remote.close()


def main(argv: Sequence[str] | None = None, *, confirmation_provider: Callable[[Mapping], Mapping | None] | None = None) -> int:
    parser = build_parser()
    opts = parser.parse_args(argv)
    try:
        if opts.command == "contract":
            result = compatibility(require_cloud_platform=opts.cloud)
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            return 0 if result.compatible else 2

        if opts.command in {"once", "watch"}:
            return _run_installed_agent(opts, confirmation_provider)

        assert_compatible(require_cloud_platform=opts.command == "pair")
        if opts.command == "pair":
            args = [
                "pair",
                "--base-url",
                opts.base_url,
                "--pair-code",
                opts.pair_code,
                "--device-label",
                opts.device_label,
                "--workspace",
                str(Path(opts.workspace).expanduser().resolve()),
            ]
            if opts.agent_dir:
                args.extend(["--agent-dir", opts.agent_dir])
            if opts.local_endpoint:
                args.append("--local-endpoint")
            return run_cli(args)
        if opts.command == "status":
            args = ["agent", "status"]
            if opts.agent_dir:
                args.extend(["--agent-dir", opts.agent_dir])
            return run_cli(args)
        if opts.command == "run":
            resolved = pipeline_id(opts.pipeline)
            if opts.descriptor_json:
                descriptor = json.loads(opts.descriptor_json)
                if not isinstance(descriptor, dict):
                    raise ProductContractError("descriptor_invalid")
            elif opts.workspace_ref:
                descriptor = {"workspace_ref": safe_workspace_ref(opts.workspace_ref)}
            else:
                parser.error("run requires --descriptor-json or --workspace-ref")
            return run_cli(
                [
                    "run",
                    resolved,
                    "--workspace",
                    str(Path(opts.workspace).expanduser().resolve()),
                    "--descriptor-json",
                    json.dumps(descriptor, ensure_ascii=False, separators=(",", ":")),
                ]
            )
    except (ProductContractError, json.JSONDecodeError) as exc:
        code = getattr(exc, "code", "descriptor_invalid")
        message = {
            "package_incompatible": "策划台组件未安装或版本不兼容，请安装匹配的版本。",
            "catalog_mismatch": "策划台的流程目录与本机不一致，请更新组件。",
            "agent_not_paired": "这台电脑尚未配对，请先连接策划台。",
            "upstream_platform_unsupported": "这台电脑暂不支持配对。",
        }.get(code, "无法执行，请检查任务内容。")
        print(message, file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
