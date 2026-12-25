#!/usr/bin/env python3
"""Standalone fake Planning Desk CLI matching the finalized 2026-12-25 06:16 contract.

Backed by a JSON state file. Never calls any real service, model, or network.
"""
from __future__ import annotations

import base64
import copy
import fcntl
import io
import json
import os
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.atomic_write import write_json_atomic, write_text_atomic  # noqa: E402

ALLOWED_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/webp"})
IMAGE_MAX_EDGE = 800
IMAGE_MAX_BYTES = 256 * 1024


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _expires_iso() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(timespec="seconds")


def _new_seg_id() -> str:
    return f"p_{uuid.uuid4().hex[:12]}"


def default_state() -> dict[str, Any]:
    initial_segments = [
        {"id": "p_111111111111", "text": "断更一个月，我以为是懒。"},
        {"id": "p_222222222222", "text": "其实是怕：怕发出去没人看。"},
        {"id": "p_333333333333", "text": "做得不好，也先发出去。"},
    ]
    return {
        "mode": "ok",
        "askPolicy": "auto",
        "refsError": None,
        "sleepSeconds": 30.0,
        "pidFile": None,
        "dailyCapCny": "5.00",
        "dailySpentCny": "0.34",
        "nextWorkNum": 1,
        "nextAskNum": 1,
        "nextRefNum": 1,
        "idempotency": {},
        "calls": [],
        "works": {
            "w_demo": {
                "work": "w_demo",
                "title": "断更一个月的复盘",
                "version": 1,
                "foreign": False,
                "segments": copy.deepcopy(initial_segments),
                "history": {"1": copy.deepcopy(initial_segments)},
                "versions": [
                    {
                        "version": 1,
                        "at": _now_iso(),
                        "editSource": "planning_desk",
                        "editSourceName": None,
                        "what": "初稿",
                        "isFinal": False,
                    },
                ],
                "refs": [],
                "session": {"conversationTurns": []},
                "pendingCandidate": None,
                "nods": [],
                "openUrl": "https://desk.example/works/w_demo",
                "estimateCny": "0.02",
            },
        },
    }


def read_state(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_state(path: Path, state: dict[str, Any]) -> None:
    write_json_atomic(
        Path(path),
        state,
        random_temp=True,
        fsync=True,
        cleanup="always",
        ensure_ascii=False,
        indent=2,
    )


@contextmanager
def _locked_state(path: Path):
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _apply_edits(
    segments: list[dict[str, str]],
    edits: list[dict[str, Any]],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    out = [dict(seg) for seg in segments]
    added: list[dict[str, Any]] = []
    # 同一锚点（含 ""）连插几条时，按提交的先后排：后交的排在先交的后面。
    last_inserted_id: dict[str, str] = {}
    for index, edit in enumerate(edits):
        if edit.get("drop"):
            target_id = edit.get("id")
            out = [seg for seg in out if seg["id"] != target_id]
        elif "after" in edit:
            seg_id = _new_seg_id()
            new_seg = {"id": seg_id, "text": str(edit.get("text", ""))}
            anchor = str(edit.get("after") or "")
            prev_id = last_inserted_id.get(anchor)
            if prev_id is not None:
                pos = next((i for i, seg in enumerate(out) if seg["id"] == prev_id), None)
                if pos is not None:
                    out.insert(pos + 1, new_seg)
                elif not anchor:
                    out.insert(0, new_seg)
                else:
                    anchor_pos = next((i for i, seg in enumerate(out) if seg["id"] == anchor), None)
                    out.append(new_seg) if anchor_pos is None else out.insert(anchor_pos + 1, new_seg)
            elif not anchor:
                out.insert(0, new_seg)
            else:
                pos = next((i for i, seg in enumerate(out) if seg["id"] == anchor), None)
                if pos is None:
                    out.append(new_seg)
                else:
                    out.insert(pos + 1, new_seg)
            last_inserted_id[anchor] = seg_id
            added.append({"index": index, "id": seg_id})
        else:
            target_id = edit.get("id")
            for seg in out:
                if seg["id"] == target_id:
                    seg["text"] = str(edit.get("text", ""))
                    break
    return out, added


def _check_allowed_keys(payload: dict[str, Any], allowed: set[str], label: str) -> str | None:
    extra = sorted(k for k in payload if k not in allowed)
    if extra:
        return f"{label} 包含不认识的字段: {', '.join(extra)}"
    return None


def _record_payload_keys(state: dict[str, Any], payload: dict[str, Any]) -> None:
    if state.get("calls"):
        state["calls"][-1]["payloadKeys"] = sorted(payload.keys())


def _find_conflicts(
    base_segs: list[dict[str, str]],
    cur_segs: list[dict[str, str]],
    edits: list[dict[str, Any]],
) -> list[dict[str, str | None]]:
    base_map = {s["id"]: s["text"] for s in base_segs}
    cur_map = {s["id"]: s["text"] for s in cur_segs}
    conflicts: list[dict[str, str | None]] = []
    for edit in edits:
        if "after" in edit:
            after = edit.get("after")
            if after and after in base_map and after not in cur_map:
                conflicts.append({
                    "id": str(after),
                    "base_text": base_map.get(str(after)),
                    "current_text": None,
                    "incoming_text": str(edit.get("text", "")),
                })
        else:
            target_id = str(edit.get("id", ""))
            if not target_id:
                continue
            if base_map.get(target_id) != cur_map.get(target_id):
                conflicts.append({
                    "id": target_id,
                    "base_text": base_map.get(target_id),
                    "current_text": cur_map.get(target_id),
                    "incoming_text": None if edit.get("drop") else str(edit.get("text", "")),
                })
    return conflicts


def edit_on_desk(
    state_path: Path,
    work_id: str,
    edits: list[dict[str, Any]],
    *,
    edit_source: str = "planning_desk",
    edit_source_name: str | None = None,
) -> int:
    with _locked_state(Path(state_path)):
        state = read_state(state_path)
        work = state["works"][work_id]
        work["segments"], _ = _apply_edits(work["segments"], edits)
        work["version"] += 1
        work.setdefault("history", {})[str(work["version"])] = copy.deepcopy(work["segments"])
        work["versions"].insert(0, {
            "version": work["version"],
            "at": _now_iso(),
            "editSource": edit_source,
            "editSourceName": edit_source_name,
            "what": "在策划台改的",
            "isFinal": False,
        })
        write_state(state_path, state)
        return work["version"]


def approve_nod(state_path: Path, work_id: str, pending_id: str) -> None:
    with _locked_state(Path(state_path)):
        state = read_state(state_path)
        work = state["works"][work_id]
        nod = next(n for n in work["nods"] if n["pending_id"] == pending_id)
        if nod["status"] != "done":
            est = Decimal(nod["estimateCny"])
            state["dailySpentCny"] = _format_money(Decimal(state["dailySpentCny"]) + est)
            candidate = _build_candidate(work, nod["targets"], nod["prompt"], nod["estimateCny"])
            nod["status"] = "done"
            nod["candidate"] = candidate
            nod["say"] = f"改好了 {len(candidate['items'])} 段。"
            work["pendingCandidate"] = candidate
            work.setdefault("session", {"conversationTurns": []})["conversationTurns"].extend([
                {"who": "me", "text": nod["prompt"]},
                {"who": "ai", "text": nod["say"]},
            ])
        write_state(state_path, state)


def _emit(payload: dict[str, Any], exit_code: int = 0) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return exit_code


def _err(
    code: str,
    say: str,
    retry: str | None,
    exit_code: int,
    *,
    data: dict[str, Any] | None = None,
) -> int:
    body: dict[str, Any] = {
        "ok": False,
        "error": {"code": code, "say": say, "retry": retry},
        "next": [],
    }
    if data is not None:
        body["data"] = data
    return _emit(body, exit_code)


def _flag_value(args: list[str], flag: str) -> str | None:
    try:
        idx = args.index(flag)
    except ValueError:
        return None
    if idx + 1 >= len(args):
        return None
    return args[idx + 1]


def _read_stdin_json(args: list[str]) -> dict[str, Any]:
    if "--input" in args:
        idx = args.index("--input")
        if idx + 1 < len(args) and args[idx + 1] == "-":
            return json.loads(sys.stdin.read())
    return {}


def _format_money(val: Decimal) -> str:
    return f"{val:.2f}"


def _build_candidate(work: dict[str, Any], targets: list[str], say: str, actual_cny: str) -> dict[str, Any]:
    seg_map = {s["id"]: s["text"] for s in work["segments"]}
    items = [
        {"id": tid, "text": f"{seg_map.get(tid, '')}（已按「{say[:12]}」润色）"}
        for tid in targets
    ]
    return {"items": items, "actual_cny": actual_cny}


def _handle_mode(state: dict[str, Any], work_id: str | None) -> int | None:
    mode = state.get("mode", "ok")
    if mode == "ok":
        return None
    if mode == "away":
        return _err("retry_later", "连不上策划台，稍后再试", "later", 5)
    if mode == "timeout":
        pid_file = state.get("pidFile")
        if pid_file:
            write_text_atomic(Path(pid_file), str(os.getpid()))
        time.sleep(float(state.get("sleepSeconds", 30.0)))
        return _emit({"ok": True, "data": {}}, 0)
    if mode == "denied":
        return _err("unauthenticated", "还没允许这台电脑操作策划台", "login", 3)
    if mode == "foreign":
        return _err("forbidden", "这篇没有交到这台电脑", None, 3)
    if mode == "version_changed":
        work = state["works"].get(work_id or "w_demo", {})
        cur_segs = work.get("segments", [])
        cur_ver = work.get("version", 1)
        return _err(
            "version_changed",
            "这篇稿子刚被改过，先重新读一次",
            "reread",
            5,
            data={
                "conflicts": [
                    {
                        "id": cur_segs[0]["id"] if cur_segs else "p_000000000000",
                        "base_text": "原句",
                        "current_text": cur_segs[0]["text"] if cur_segs else "",
                        "incoming_text": "新句",
                    }
                ],
                "current_segments": cur_segs,
                "current_version": cur_ver,
            },
        )
    if mode == "bad_json":
        sys.stdout.write("{not valid json\n")
        sys.stdout.flush()
        return 0
    if mode == "missing_ok":
        return _emit({"data": {}}, 0)
    if mode == "missing_version":
        return _emit({"ok": True, "data": {"segments": []}}, 0)
    if mode == "dup_segment_id":
        return _emit({
            "ok": True,
            "data": {
                "version": 1,
                "copyText": "a\nb",
                "segments": [{"id": "p_111111111111", "text": "a"}, {"id": "p_111111111111", "text": "b"}],
            },
        }, 0)
    if mode == "empty_segment_id":
        return _emit({"ok": True, "data": {"version": 1, "copyText": "a", "segments": [{"id": "", "text": "a"}]}}, 0)
    return _err("unknown_mode", f"未知测试模式 {mode}", None, 2)


def _check_work(state: dict[str, Any], work_id: str) -> tuple[dict[str, Any] | None, int | None]:
    work = state["works"].get(work_id)
    if work is None:
        return None, _err("not_found", "找不到这篇稿子", None, 2)
    if work.get("foreign"):
        return None, _err("forbidden", "这篇没有交到这台电脑", None, 3)
    return work, None


def _public_nods(work: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "pending_id": n["pending_id"],
            "status": n["status"],
            "candidate": n.get("candidate"),
            "say": n.get("say"),
            "expires_at": n.get("expires_at"),
        }
        for n in work.get("nods", [])
    ]


def _validate_received_image(payload: dict[str, Any]) -> str | None:
    from PIL import Image

    mime = payload.get("mimeType")
    if mime not in ALLOWED_IMAGE_MIMES:
        return f"不支持的图片格式: {mime}"
    try:
        raw = base64.b64decode(payload.get("dataBase64", ""))
    except Exception:
        return "图片数据不是合法 base64"
    if len(raw) > IMAGE_MAX_BYTES:
        return f"图片超过 {IMAGE_MAX_BYTES} 字节"
    with Image.open(io.BytesIO(raw)) as img:
        if max(img.size) > IMAGE_MAX_EDGE:
            return f"图片最长边超过 {IMAGE_MAX_EDGE}px: {img.size}"
    return None


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    state_arg = _flag_value(raw_argv, "--state")
    if not state_arg:
        return _err("invalid_arguments", "缺少 --state 参数", None, 2)
    state_path = Path(state_arg)

    idx = raw_argv.index("--state")
    cmd_args = raw_argv[:idx] + raw_argv[idx + 2:]

    with _locked_state(state_path):
        state = read_state(state_path)
        state.setdefault("calls", []).append({"argv": raw_argv, "at": _now_iso()})
        write_state(state_path, state)

        inferred_work = cmd_args[2] if len(cmd_args) >= 3 and cmd_args[:2] in (["works", "show"], ["works", "draft"], ["works", "quote"], ["handoff", "show"]) else None
        mode_rc = _handle_mode(state, inferred_work)
        if mode_rc is not None:
            return mode_rc

        # works show <work> [--version N]
        if cmd_args[:2] == ["works", "show"] and len(cmd_args) >= 3:
            work_id = cmd_args[2]
            work, err_rc = _check_work(state, work_id)
            if err_rc is not None:
                return err_rc
            assert work is not None

            ver_arg = _flag_value(cmd_args, "--version")
            if ver_arg is not None:
                ver_num = int(ver_arg)
                hist = work.get("history", {}).get(str(ver_num))
                if hist is None:
                    return _err("not_found", "找不到这一版", None, 2)
                segments = hist
            else:
                ver_num = work["version"]
                segments = work["segments"]

            refs_value: Any = {"error": state["refsError"]} if state.get("refsError") else work.get("refs", [])
            return _emit({
                "ok": True,
                "data": {
                    "version": ver_num,
                    "copyText": "\n".join(s["text"] for s in segments),
                    "segments": segments,
                    "versions": work["versions"],
                    "refs": refs_value,
                    "openUrl": work["openUrl"],
                    "session": work.get("session", {"conversationTurns": []}),
                    "pendingCandidate": work.get("pendingCandidate"),
                    "nods": _public_nods(work),
                },
                "next": [],
                "waiting": None,
                "cost": None,
            }, 0)

        # works quote <work> --input -
        if cmd_args[:2] == ["works", "quote"] and len(cmd_args) >= 3:
            work_id = cmd_args[2]
            work, err_rc = _check_work(state, work_id)
            if err_rc is not None:
                return err_rc
            assert work is not None
            payload = _read_stdin_json(cmd_args)
            _record_payload_keys(state, payload)
            bad = _check_allowed_keys(payload, {"say", "targets", "version"}, "works quote")
            if bad is not None:
                return _err("invalid_arguments", bad, None, 2)
            write_state(state_path, state)
            est_str = str(work.get("estimateCny", "0.02"))
            return _emit({
                "ok": True,
                "data": {
                    "daily_cap_cny": state["dailyCapCny"],
                    "daily_spent_cny": state["dailySpentCny"],
                    "autoCostMode": "studio_daily_cap" if state.get("askPolicy") == "auto" else "ask_each_time",
                },
                "next": [],
                "waiting": None,
                "cost": {"estimate_cny": est_str, "calls": 1, "run_with": f"--max-cost {est_str}"},
            }, 0)

        # works draft <work> --kind patch|revise --input -
        if cmd_args[:2] == ["works", "draft"] and len(cmd_args) >= 3:
            work_id = cmd_args[2]
            work, err_rc = _check_work(state, work_id)
            if err_rc is not None:
                return err_rc
            assert work is not None
            kind = _flag_value(cmd_args, "--kind")
            payload = _read_stdin_json(cmd_args)
            _record_payload_keys(state, payload)

            if kind == "patch":
                bad = _check_allowed_keys(payload, {"version", "edits"}, "works draft --kind patch")
                if bad is not None:
                    return _err("invalid_arguments", bad, None, 2)
                base_version = int(payload.get("version", 0))
                edits = list(payload.get("edits", []))
                for edit in edits:
                    if not isinstance(edit, dict):
                        return _err("invalid_arguments", "edits 条目必须是对象", None, 2)
                    if edit.get("drop"):
                        bad_edit = _check_allowed_keys(edit, {"id", "drop"}, "edits(drop)")
                    elif "after" in edit:
                        bad_edit = _check_allowed_keys(edit, {"after", "text"}, "edits(after)")
                    else:
                        bad_edit = _check_allowed_keys(edit, {"id", "text"}, "edits(replace)")
                    if bad_edit is not None:
                        return _err("invalid_arguments", bad_edit, None, 2)
                if base_version != work["version"]:
                    base_hist = work.get("history", {}).get(str(base_version))
                    if base_hist is None:
                        return _err(
                            "version_changed",
                            "这篇稿子刚被改过，先重新读一次",
                            "reread",
                            5,
                            data={
                                "conflicts": [],
                                "current_segments": work["segments"],
                                "current_version": work["version"],
                            },
                        )
                    conflicts = _find_conflicts(base_hist, work["segments"], edits)
                    if conflicts:
                        return _err(
                            "version_changed",
                            "这篇稿子刚被改过，先重新读一次",
                            "reread",
                            5,
                            data={
                                "conflicts": conflicts,
                                "current_segments": work["segments"],
                                "current_version": work["version"],
                            },
                        )
                known_ids = {s["id"] for s in work["segments"]}
                for edit in edits:
                    if edit.get("drop"):
                        target_id = str(edit.get("id") or "")
                        if target_id not in known_ids:
                            return _err("invalid_arguments", f"找不到段落: {target_id}", None, 2)
                    elif "after" in edit:
                        anchor = str(edit.get("after") or "")
                        if anchor and anchor not in known_ids:
                            return _err("invalid_arguments", f"找不到插段位置: {anchor}", None, 2)
                    else:
                        target_id = str(edit.get("id") or "")
                        if target_id not in known_ids:
                            return _err("invalid_arguments", f"找不到段落: {target_id}", None, 2)
                new_segments, added = _apply_edits(work["segments"], edits)
                if not new_segments:
                    return _err("invalid_arguments", "至少留一段", None, 2)
                if [s["text"] for s in new_segments] == [s["text"] for s in work["segments"]]:
                    write_state(state_path, state)
                    return _emit({
                        "ok": True,
                        "data": {
                            "version": work["version"],
                            "segments": work["segments"],
                            "added": [],
                            "unchanged": True,
                        },
                        "next": [],
                        "waiting": None,
                        "cost": None,
                    }, 0)
                work["segments"] = new_segments
                work["version"] += 1
                work.setdefault("history", {})[str(work["version"])] = copy.deepcopy(work["segments"])
                work["versions"].insert(0, {
                    "version": work["version"],
                    "at": _now_iso(),
                    "editSource": "studio",
                    "editSourceName": None,
                    "what": "在制作台改的",
                    "isFinal": False,
                })
                envelope = {
                    "ok": True,
                    "data": {
                        "version": work["version"],
                        "segments": work["segments"],
                        "added": added,
                        "unchanged": False,
                    },
                    "next": [],
                    "waiting": None,
                    "cost": None,
                }
                write_state(state_path, state)
                return _emit(envelope, 0)

            if kind == "revise":
                bad = _check_allowed_keys(
                    payload,
                    {"version", "say", "targets", "studioUserClicked"},
                    "works draft --kind revise",
                )
                if bad is not None:
                    return _err("invalid_arguments", bad, None, 2)
                pending_id = f"pend_{state['nextAskNum']}"
                state["nextAskNum"] += 1
                say = str(payload.get("say", ""))
                targets = [str(t) for t in payload.get("targets", [])]
                studio_clicked = payload.get("studioUserClicked") is True
                est_str = str(work.get("estimateCny", "0.02"))
                est = Decimal(est_str)
                cap = Decimal(str(state["dailyCapCny"]))
                spent = Decimal(str(state["dailySpentCny"]))
                policy = state.get("askPolicy", "auto")

                if policy == "failed":
                    envelope = {
                        "ok": True,
                        "data": {"state": "failed", "pending_id": pending_id, "reply": "这次没改出来，稍后再试。"},
                        "next": [],
                        "waiting": None,
                        "cost": None,
                    }
                    rc = 0
                elif policy == "running":
                    work.setdefault("nods", []).append({
                        "pending_id": pending_id,
                        "status": "running",
                        "candidate": None,
                        "say": "正在改稿，稍等一下。",
                        "expires_at": _expires_iso(),
                        "prompt": say,
                        "targets": targets,
                        "estimateCny": est_str,
                    })
                    envelope = {
                        "ok": True,
                        "data": {"state": "running", "pending_id": pending_id},
                        "next": [{"cmd": f"mediapilot works show {work_id}", "why": "看改稿进度"}],
                        "waiting": {"on": "job", "say": "正在改稿，稍等一下。", "pending_id": pending_id},
                        "cost": None,
                    }
                    rc = 0
                elif policy == "agent":
                    reason = "agent"
                    envelope, rc = _waiting_nod(state, work, pending_id, say, targets, est_str, reason, "agent 交来的，请去策划台点一下。")
                elif not studio_clicked:
                    reason = "not_clicked"
                    envelope, rc = _waiting_nod(state, work, pending_id, say, targets, est_str, reason, "没带网页点击标记，请去策划台点一下。")
                elif policy == "cap" or (policy == "auto" and spent + est > cap):
                    reason = "daily_cap"
                    envelope, rc = _waiting_nod(
                        state, work, pending_id, say, targets, est_str, reason,
                        f"今天在这里用了 {state['dailySpentCny']} 元，到你定的数了。点完这边自己接着改。",
                        extra_waiting={"daily_spent_cny": state["dailySpentCny"], "daily_cap_cny": state["dailyCapCny"]},
                    )
                elif policy == "ask":
                    reason = "ask_each_time"
                    envelope, rc = _waiting_nod(state, work, pending_id, say, targets, est_str, reason, f"约 {est_str} 元，你定的是每次都问。点完这边自己接着改。")
                else:
                    state["dailySpentCny"] = _format_money(spent + est)
                    candidate = _build_candidate(work, targets, say, est_str)
                    work["pendingCandidate"] = candidate
                    work.setdefault("session", {"conversationTurns": []})["conversationTurns"].extend([
                        {"who": "me", "text": say},
                        {"who": "ai", "text": f"改好了 {len(candidate['items'])} 段。"},
                    ])
                    envelope = {
                        "ok": True,
                        "data": {
                            "state": "done",
                            "pending_id": pending_id,
                            "candidate": candidate,
                            "reply": f"改好了 {len(candidate['items'])} 段。",
                            "daily_spent_cny": state["dailySpentCny"],
                            "daily_cap_cny": state["dailyCapCny"],
                            "openUrl": work["openUrl"],
                        },
                        "next": [],
                        "waiting": None,
                        "cost": {"estimate_cny": est_str, "actual_cny": est_str, "calls": 1},
                    }
                    rc = 0

                write_state(state_path, state)
                return _emit(envelope, rc)

            return _err("invalid_arguments", f"不支持的 draft 类型: {kind}", None, 2)

        # links add <url> --input -
        if cmd_args[:2] == ["links", "add"] and len(cmd_args) >= 3:
            url = cmd_args[2]
            payload = _read_stdin_json(cmd_args)
            _record_payload_keys(state, payload)
            bad = _check_allowed_keys(payload, {"url", "work", "title", "note"}, "links add")
            if bad is not None:
                return _err("invalid_arguments", bad, None, 2)
            work_id = str(payload.get("work", "w_demo"))
            work, err_rc = _check_work(state, work_id)
            if err_rc is not None:
                return err_rc
            assert work is not None
            ref_entry = {
                "id": f"r_{state['nextRefNum']}",
                "kind": "link",
                "title": payload.get("title"),
                "note": payload.get("note"),
                "url": url,
            }
            state["nextRefNum"] += 1
            work.setdefault("refs", []).append(ref_entry)
            envelope = {"ok": True, "data": {"ref": ref_entry}, "next": [], "waiting": None, "cost": None}
            write_state(state_path, state)
            return _emit(envelope, 0)

        # works add <work> --input - (image thumbnail)
        if cmd_args[:2] == ["works", "add"] and len(cmd_args) >= 3:
            work_id = cmd_args[2]
            work, err_rc = _check_work(state, work_id)
            if err_rc is not None:
                return err_rc
            assert work is not None
            payload = _read_stdin_json(cmd_args)
            _record_payload_keys(state, payload)
            bad = _check_allowed_keys(payload, {"kind", "mimeType", "dataBase64", "title", "note"}, "works add")
            if bad is not None:
                return _err("invalid_arguments", bad, None, 2)
            bad_img = _validate_received_image(payload)
            if bad_img is not None:
                return _err("invalid_arguments", bad_img, None, 2)
            ref_id = f"r_{state['nextRefNum']}"
            state["nextRefNum"] += 1
            ref_entry = {
                "id": ref_id,
                "kind": "image",
                "title": payload.get("title"),
                "note": payload.get("note"),
                "url": f"https://desk.example/refs/{ref_id}",
            }
            work.setdefault("refs", []).append(ref_entry)
            envelope = {"ok": True, "data": {"ref": ref_entry}, "next": [], "waiting": None, "cost": None}
            write_state(state_path, state)
            return _emit(envelope, 0)

        # works new --input -
        if cmd_args[:2] == ["works", "new"]:
            payload = _read_stdin_json(cmd_args)
            _record_payload_keys(state, payload)
            bad = _check_allowed_keys(payload, {"title"}, "works new")
            if bad is not None:
                return _err("invalid_arguments", bad, None, 2)
            work_id = f"w_{state['nextWorkNum']}"
            state["nextWorkNum"] += 1
            work = {
                "work": work_id,
                "title": str(payload.get("title", "")),
                "version": 1,
                "foreign": False,
                "segments": [],
                "history": {"1": []},
                "versions": [
                    {
                        "version": 1,
                        "at": _now_iso(),
                        "editSource": "studio",
                        "editSourceName": None,
                        "what": "从制作台放上来",
                        "isFinal": False,
                    },
                ],
                "refs": [],
                "session": {"conversationTurns": []},
                "pendingCandidate": None,
                "nods": [],
                "openUrl": f"https://desk.example/works/{work_id}",
                "estimateCny": "0.02",
            }
            state["works"][work_id] = work
            envelope = {
                "ok": True,
                "data": {"work": work_id, "version": 1, "segments": [], "openUrl": work["openUrl"]},
                "next": [],
                "waiting": None,
                "cost": None,
            }
            write_state(state_path, state)
            return _emit(envelope, 0)

        # handoff show <work>
        if cmd_args[:2] == ["handoff", "show"] and len(cmd_args) >= 3:
            work_id = cmd_args[2]
            work, err_rc = _check_work(state, work_id)
            if err_rc is not None:
                return err_rc
            assert work is not None
            return _emit({
                "ok": True,
                "data": {
                    "work": work_id,
                    "version": work["version"],
                    "finalVersion": next((v["version"] for v in work["versions"] if v.get("isFinal")), None),
                    "state": "delivered",
                    "openUrl": work["openUrl"],
                    "segments": work["segments"],
                },
                "next": [],
                "waiting": None,
                "cost": None,
            }, 0)

        return _err("invalid_arguments", f"未知命令: {' '.join(cmd_args)}", None, 2)


def _waiting_nod(
    state: dict[str, Any],
    work: dict[str, Any],
    pending_id: str,
    say: str,
    targets: list[str],
    est_str: str,
    reason: str,
    waiting_say: str,
    *,
    extra_waiting: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int]:
    expires_at = _expires_iso()
    work.setdefault("nods", []).append({
        "pending_id": pending_id,
        "status": "pending",
        "candidate": None,
        "say": waiting_say,
        "expires_at": expires_at,
        "prompt": say,
        "targets": targets,
        "estimateCny": est_str,
    })
    waiting: dict[str, Any] = {
        "on": "user",
        "reason": reason,
        "say": waiting_say,
        "url": work["openUrl"],
        "pending_id": pending_id,
        "expires_at": expires_at,
    }
    if extra_waiting:
        waiting.update(extra_waiting)
    return {
        "ok": True,
        "data": {"state": "ask", "pending_id": pending_id},
        "next": [],
        "waiting": waiting,
        "cost": {"estimate_cny": est_str, "calls": 1, "run_with": f"--max-cost {est_str}"},
    }, 4


if __name__ == "__main__":
    raise SystemExit(main())
