from __future__ import annotations

import copy
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import runtime_paths  # noqa: E402

SHORTCUT_DIR = ROOT / "scripts" / "intake" / "shortcuts"
PLIST_PATH = SHORTCUT_DIR / "desk-cut.plist"
SIGNED_SHORTCUT_PATH = SHORTCUT_DIR / "desk-cut.shortcut"
INSTALL_DOC_PATH = SHORTCUT_DIR / "安装说明.md"

EXPECTED_SHORTCUT_NAME = "desk-cut"
EXPECTED_ALBUM_NAME = "建议删"
OTHER_ALBUM_NAME = "特别好"

# Strictly native iOS Shortcuts actions allowed in desk-cut.plist.
ALLOWED_NATIVE_ACTIONS = frozenset(
    {
        "is.workflow.actions.comment",
        "is.workflow.actions.gettext",
        "is.workflow.actions.setvariable",
        "is.workflow.actions.getvariable",
        "is.workflow.actions.conditional",
        "is.workflow.actions.alert",
        "is.workflow.actions.exit",
        "is.workflow.actions.text.match",
        "is.workflow.actions.detect.number",
        "is.workflow.actions.filter.photos",
        "is.workflow.actions.count",
        "is.workflow.actions.repeat.each",
        "is.workflow.actions.properties.images",
        "is.workflow.actions.text.combine",
        "is.workflow.actions.deletephotos",
    }
)

# Forbidden actions that would violate no-auto-redirect / no-network / no-script rules.
FORBIDDEN_ACTIONS = frozenset(
    {
        "is.workflow.actions.openurl",
        "is.workflow.actions.downloadurl",
        "is.workflow.actions.url",
        "is.workflow.actions.getcontentsofurl",
        "is.workflow.actions.runworkflow",
        "is.workflow.actions.runshellscript",
        "is.workflow.actions.runapplescript",
        "is.workflow.actions.runsshscript",
        "is.workflow.actions.share",
        "is.workflow.actions.sendmessage",
        "is.workflow.actions.sendemail",
    }
)


@dataclass(frozen=True)
class FakePhoto:
    local_id: str
    name: str
    date_taken: str
    file_size: int
    media_type: str = "Image"
    secret_payload: str = "SYNTH_PIXEL_BYTES_DO_NOT_LEAK"


@dataclass
class FakePhotoLibrary:
    """In-memory synthetic Photos library backed by an isolated temp media root."""

    media_root: Path
    albums: list[tuple[str, list[FakePhoto]]] = field(default_factory=list)
    permission: str = "authorized"  # authorized | denied | limited_unreadable
    enforce_unique_album: bool = False
    on_query: Callable[[int, "FakePhotoLibrary"], None] | None = None
    query_count: int = 0
    deleted_ids: list[str] = field(default_factory=list)
    delete_prompts: list[int] = field(default_factory=list)

    def find_photos_in_album(self, album_name: str, sort_property: str | None, sort_order: str | None) -> list[FakePhoto]:
        self.query_count += 1
        if self.on_query is not None:
            self.on_query(self.query_count, self)

        if self.permission == "denied":
            raise PermissionError("photo_library_permission_denied")
        if self.permission == "limited_unreadable":
            return []

        matches = [photos for title, photos in self.albums if title == album_name]
        if not matches:
            return []
        if len(matches) > 1:
            if self.enforce_unique_album:
                raise RuntimeError("duplicate_target_album")
            # Simulate iOS merging photos across same-named albums.
            combined: list[FakePhoto] = []
            seen: set[str] = set()
            for group in matches:
                for item in group:
                    if item.local_id not in seen:
                        seen.add(item.local_id)
                        combined.append(item)
            result = combined
        else:
            result = list(matches[0])

        if sort_property == "Creation Date":
            result.sort(key=lambda p: (p.date_taken, p.name), reverse=(sort_order == "Latest First"))
        return result

    def delete_photos(self, photos: list[FakePhoto], *, user_confirmed_system_dialog: bool) -> int:
        self.delete_prompts.append(len(photos))
        if not user_confirmed_system_dialog:
            return 0
        target_ids = {p.local_id for p in photos}
        self.deleted_ids.extend(p.local_id for p in photos)
        new_albums: list[tuple[str, list[FakePhoto]]] = []
        for title, items in self.albums:
            new_albums.append((title, [p for p in items if p.local_id not in target_ids]))
        self.albums = new_albums
        return len(target_ids)


@dataclass
class ExecutionReceipt:
    status: str  # confirmed_deleted | cancelled_pre_alert | cancelled_system_dialog | stopped | blocked_error
    alerts_shown: list[dict[str, Any]] = field(default_factory=list)
    reached_delete_action: bool = False
    deleted_count: int = 0
    query_calls: int = 0
    stop_reason: str = ""
    error_code: str | None = None
    trace_lines: list[str] = field(default_factory=list)

    def to_sanitized_summary(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reachedDeleteAction": self.reached_delete_action,
            "deletedCount": self.deleted_count,
            "queryCalls": self.query_calls,
            "alertCount": len(self.alerts_shown),
            "stopReason": self.stop_reason,
            "errorCode": self.error_code,
        }


def inspect_shortcut_package(raw_bytes: bytes) -> dict[str, Any]:
    """Check whether raw bytes are a signed Apple Shortcut package vs an unsigned plist.

    Apple signed .shortcut files are wrapped in an Apple Encrypted Archive (AEA1)
    envelope (magic bytes b'AEA1'). Renaming an XML or binary plist to .shortcut
    MUST be rejected as unsigned and not importable on modern iOS.
    """
    if not raw_bytes:
        return {"importable_format": False, "signed_envelope": False, "reason": "empty_package"}
    if raw_bytes.startswith(b"AEA1"):
        return {
            "importable_format": True,
            "signed_envelope": True,
            "trust_verified_on_device": False,
            "reason": "aea1_signed_envelope_detected",
        }
    stripped = raw_bytes.lstrip()
    if stripped.startswith(b"<?xml") or stripped.startswith(b"<!DOCTYPE plist") or stripped.startswith(b"<plist"):
        return {
            "importable_format": False,
            "signed_envelope": False,
            "reason": "unsigned_xml_plist_not_importable",
        }
    if raw_bytes.startswith(b"bplist00"):
        return {
            "importable_format": False,
            "signed_envelope": False,
            "reason": "unsigned_binary_plist_not_importable",
        }
    return {"importable_format": False, "signed_envelope": False, "reason": "unknown_shortcut_container"}


def _parse_range_start(range_key: str) -> int:
    m = re.match(r"^\{(\d+),\s*(\d+)\}$", range_key)
    if not m:
        raise ValueError(f"invalid attachmentsByRange key: {range_key!r}")
    return int(m.group(1))


class ShortcutPlistInterpreter:
    """Executes the actual WFWorkflowActions parsed from desk-cut.plist."""

    def __init__(self, workflow: dict[str, Any]) -> None:
        self.workflow = workflow
        self.actions: list[dict[str, Any]] = workflow["WFWorkflowActions"]
        self._block_map = self._index_control_flow()

    def _index_control_flow(self) -> dict[str, dict[str, int]]:
        blocks: dict[str, dict[str, int]] = {}
        for idx, action in enumerate(self.actions):
            ident = action["WFWorkflowActionIdentifier"]
            params = action.get("WFWorkflowActionParameters", {})
            if ident in ("is.workflow.actions.conditional", "is.workflow.actions.repeat.each"):
                gid = params["GroupingIdentifier"]
                mode = params["WFControlFlowMode"]
                entry = blocks.setdefault(gid, {})
                if mode == 0:
                    entry["start"] = idx
                elif mode == 1:
                    entry["else"] = idx
                elif mode == 2:
                    entry["end"] = idx
        return blocks

    def _resolve_ref(
        self,
        ref: dict[str, Any],
        *,
        shortcut_input: Any,
        variables: dict[str, Any],
        outputs: dict[str, Any],
    ) -> Any:
        rtype = ref.get("Type")
        if rtype == "ExtensionInput":
            return shortcut_input
        if rtype == "Variable":
            return variables.get(ref["VariableName"])
        if rtype == "ActionOutput":
            return outputs.get(ref["OutputUUID"])
        raise ValueError(f"Unsupported reference type: {rtype!r}")

    def _resolve_value(
        self,
        param: Any,
        *,
        shortcut_input: Any,
        variables: dict[str, Any],
        outputs: dict[str, Any],
    ) -> Any:
        if isinstance(param, dict):
            stype = param.get("WFSerializationType")
            if stype == "WFTextTokenAttachment":
                return self._resolve_ref(
                    param["Value"],
                    shortcut_input=shortcut_input,
                    variables=variables,
                    outputs=outputs,
                )
            if stype == "WFTextTokenString":
                val = param["Value"]
                template: str = val["string"]
                attachments: dict[str, dict[str, Any]] = val.get("attachmentsByRange", {})
                # Replace U+FFFC placeholders from right to left so indices stay valid.
                chars = list(template)
                for rkey in sorted(attachments.keys(), key=_parse_range_start, reverse=True):
                    pos = _parse_range_start(rkey)
                    resolved = self._resolve_ref(
                        attachments[rkey],
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    replacement = "" if resolved is None else str(resolved)
                    chars[pos : pos + 1] = list(replacement)
                return "".join(chars)
            if param.get("Type") == "Variable" and "Variable" in param:
                return self._resolve_value(
                    param["Variable"],
                    shortcut_input=shortcut_input,
                    variables=variables,
                    outputs=outputs,
                )
        return param

    @staticmethod
    def _eval_condition(lhs: Any, cond: int, rhs_num: Any, rhs_str: Any) -> bool:
        if cond == 100:  # Has any value
            if lhs is None:
                return False
            if isinstance(lhs, (str, list, dict)):
                return len(lhs) > 0
            return True
        if cond == 101:  # Does not have any value
            return not ShortcutPlistInterpreter._eval_condition(lhs, 100, rhs_num, rhs_str)
        if cond in (0, 1, 2, 3):
            if lhs is None or rhs_num is None:
                return False
            a = float(lhs)
            b = float(rhs_num)
            if cond == 0:
                return a < b
            if cond == 1:
                return a <= b
            if cond == 2:
                return a > b
            if cond == 3:
                return a >= b
        if cond in (4, 5):
            if rhs_num is not None and rhs_str is None:
                if lhs is None:
                    eq = False
                else:
                    eq = float(lhs) == float(rhs_num)
            else:
                eq = ("" if lhs is None else str(lhs)) == ("" if rhs_str is None else str(rhs_str))
            return eq if cond == 4 else (not eq)
        raise ValueError(f"Unsupported WFCondition: {cond!r}")

    def run(
        self,
        shortcut_input: Any,
        library: FakePhotoLibrary,
        *,
        confirm_pre_alert: bool = True,
        confirm_system_delete: bool = True,
    ) -> ExecutionReceipt:
        receipt = ExecutionReceipt(status="stopped")
        variables: dict[str, Any] = {}
        outputs: dict[str, Any] = {}
        last_output: Any = None
        repeat_stack: list[dict[str, Any]] = []
        pc = 0

        try:
            while pc < len(self.actions):
                action = self.actions[pc]
                ident = action["WFWorkflowActionIdentifier"]
                params = action.get("WFWorkflowActionParameters", {})
                uid = params.get("UUID")
                receipt.trace_lines.append(f"step:{pc}:{ident}")

                if ident == "is.workflow.actions.comment":
                    pc += 1
                    continue

                if ident == "is.workflow.actions.gettext":
                    val = self._resolve_value(
                        params.get("WFTextActionText", ""),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    last_output = str(val)
                    if uid:
                        outputs[uid] = last_output
                    pc += 1
                    continue

                if ident == "is.workflow.actions.setvariable":
                    vname = params["WFVariableName"]
                    val = self._resolve_value(
                        params.get("WFInput"),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    variables[vname] = val
                    last_output = val
                    if uid:
                        outputs[uid] = val
                    pc += 1
                    continue

                if ident == "is.workflow.actions.getvariable":
                    val = self._resolve_value(
                        params.get("WFVariable"),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    last_output = val
                    if uid:
                        outputs[uid] = val
                    pc += 1
                    continue

                if ident == "is.workflow.actions.text.match":
                    src = self._resolve_value(
                        params.get("text", ""),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    pattern = params["WFMatchTextPattern"]
                    flags = 0 if params.get("WFMatchTextCaseSensitive", True) else re.IGNORECASE
                    src_str = "" if src is None else str(src)
                    matches = re.findall(pattern, src_str, flags=flags)
                    last_output = matches[0] if len(matches) == 1 else matches
                    if uid:
                        outputs[uid] = last_output
                    pc += 1
                    continue

                if ident == "is.workflow.actions.detect.number":
                    src = self._resolve_value(
                        params.get("WFInput", ""),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    found = re.findall(r"-?\d+(?:\.\d+)?", "" if src is None else str(src))
                    if not found:
                        last_output = None
                    else:
                        token = found[0]
                        last_output = float(token) if "." in token else int(token)
                    if uid:
                        outputs[uid] = last_output
                    pc += 1
                    continue

                if ident == "is.workflow.actions.filter.photos":
                    flt = params["WFContentItemFilter"]["Value"]
                    templates = flt["WFActionParameterFilterTemplates"]
                    assert len(templates) == 1, "expected single exact Album filter"
                    tmpl = templates[0]
                    assert tmpl["Property"] == "Album" and tmpl["Operator"] == 4
                    album_name = tmpl["Values"]["String"]
                    sort_prop = params.get("WFContentItemSortProperty")
                    sort_order = params.get("WFContentItemSortOrder")
                    photos = library.find_photos_in_album(album_name, sort_prop, sort_order)
                    last_output = photos
                    if uid:
                        outputs[uid] = photos
                    pc += 1
                    continue

                if ident == "is.workflow.actions.count":
                    items = self._resolve_value(
                        params.get("Input"),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    ctype = params.get("WFCountType", "Items")
                    if ctype != "Items":
                        raise ValueError(f"Unsupported count type: {ctype!r}")
                    if items is None:
                        cnt = 0
                    elif isinstance(items, list):
                        cnt = len(items)
                    else:
                        cnt = 1
                    last_output = cnt
                    if uid:
                        outputs[uid] = cnt
                    pc += 1
                    continue

                if ident == "is.workflow.actions.repeat.each":
                    gid = params["GroupingIdentifier"]
                    mode = params["WFControlFlowMode"]
                    block = self._block_map[gid]
                    if mode == 0:
                        items = self._resolve_value(
                            params.get("WFInput"),
                            shortcut_input=shortcut_input,
                            variables=variables,
                            outputs=outputs,
                        )
                        seq = list(items) if isinstance(items, list) else ([] if items is None else [items])
                        if not seq:
                            end_idx = block["end"]
                            end_uid = self.actions[end_idx].get("WFWorkflowActionParameters", {}).get("UUID")
                            last_output = []
                            if end_uid:
                                outputs[end_uid] = []
                            pc = end_idx + 1
                        else:
                            repeat_stack.append({"gid": gid, "items": seq, "index": 0, "results": []})
                            variables["Repeat Item"] = seq[0]
                            variables["Repeat Index"] = 1
                            pc += 1
                    elif mode == 2:
                        frame = repeat_stack[-1]
                        assert frame["gid"] == gid
                        frame["results"].append(last_output)
                        frame["index"] += 1
                        if frame["index"] < len(frame["items"]):
                            variables["Repeat Item"] = frame["items"][frame["index"]]
                            variables["Repeat Index"] = frame["index"] + 1
                            pc = block["start"] + 1
                        else:
                            repeat_stack.pop()
                            variables.pop("Repeat Item", None)
                            variables.pop("Repeat Index", None)
                            last_output = frame["results"]
                            if uid:
                                outputs[uid] = last_output
                            pc += 1
                    else:
                        raise ValueError(f"Invalid repeat.each mode: {mode}")
                    continue

                if ident == "is.workflow.actions.properties.images":
                    item = self._resolve_value(
                        params.get("WFInput"),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    prop = params["WFContentItemPropertyName"]
                    if not isinstance(item, FakePhoto):
                        raise TypeError(f"Expected FakePhoto for property {prop!r}")
                    prop_map = {
                        "Name": item.name,
                        "Date Taken": item.date_taken,
                        "File Size": str(item.file_size),
                        "Media Type": item.media_type,
                    }
                    if prop not in prop_map:
                        raise ValueError(f"Unsupported image property: {prop!r}")
                    last_output = prop_map[prop]
                    if uid:
                        outputs[uid] = last_output
                    pc += 1
                    continue

                if ident == "is.workflow.actions.text.combine":
                    items = self._resolve_value(
                        params.get("text"),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    sep_mode = params.get("WFTextSeparator", "New Lines")
                    sep = "\n" if sep_mode == "New Lines" else (" " if sep_mode == "Spaces" else params.get("WFTextCustomSeparator", ""))
                    seq = [str(x) for x in items] if isinstance(items, list) else [str(items)]
                    last_output = sep.join(seq)
                    if uid:
                        outputs[uid] = last_output
                    pc += 1
                    continue

                if ident == "is.workflow.actions.conditional":
                    gid = params["GroupingIdentifier"]
                    mode = params["WFControlFlowMode"]
                    block = self._block_map[gid]
                    if mode == 0:
                        lhs = self._resolve_value(
                            params.get("WFInput"),
                            shortcut_input=shortcut_input,
                            variables=variables,
                            outputs=outputs,
                        )
                        rhs_num = (
                            self._resolve_value(
                                params["WFNumberValue"],
                                shortcut_input=shortcut_input,
                                variables=variables,
                                outputs=outputs,
                            )
                            if "WFNumberValue" in params
                            else None
                        )
                        rhs_str = (
                            self._resolve_value(
                                params["WFConditionalActionString"],
                                shortcut_input=shortcut_input,
                                variables=variables,
                                outputs=outputs,
                            )
                            if "WFConditionalActionString" in params
                            else None
                        )
                        cond_ok = self._eval_condition(lhs, params["WFCondition"], rhs_num, rhs_str)
                        if cond_ok:
                            pc += 1
                        elif "else" in block:
                            pc = block["else"] + 1
                        else:
                            pc = block["end"] + 1
                    elif mode == 1:
                        # Finished executing the "then" branch; skip "else" branch.
                        pc = block["end"] + 1
                    elif mode == 2:
                        pc += 1
                    else:
                        raise ValueError(f"Invalid conditional mode: {mode}")
                    continue

                if ident == "is.workflow.actions.alert":
                    title = str(
                        self._resolve_value(
                            params.get("WFAlertActionTitle", ""),
                            shortcut_input=shortcut_input,
                            variables=variables,
                            outputs=outputs,
                        )
                    )
                    msg = str(
                        self._resolve_value(
                            params.get("WFAlertActionMessage", ""),
                            shortcut_input=shortcut_input,
                            variables=variables,
                            outputs=outputs,
                        )
                    )
                    cancelable = bool(params.get("WFAlertActionCancelButtonShown", True))
                    receipt.alerts_shown.append(
                        {"title": title, "message": msg, "cancelable": cancelable}
                    )
                    if cancelable and not confirm_pre_alert:
                        receipt.status = "cancelled_pre_alert"
                        receipt.stop_reason = "user_cancelled_pre_alert"
                        break
                    pc += 1
                    continue

                if ident == "is.workflow.actions.exit":
                    receipt.status = "stopped"
                    receipt.stop_reason = "explicit_exit_action"
                    break

                if ident == "is.workflow.actions.deletephotos":
                    photos = self._resolve_value(
                        params.get("photos"),
                        shortcut_input=shortcut_input,
                        variables=variables,
                        outputs=outputs,
                    )
                    assert isinstance(photos, list)
                    receipt.reached_delete_action = True
                    deleted = library.delete_photos(
                        photos,
                        user_confirmed_system_dialog=confirm_system_delete,
                    )
                    receipt.deleted_count = deleted
                    if confirm_system_delete:
                        receipt.status = "confirmed_deleted"
                    else:
                        receipt.status = "cancelled_system_dialog"
                        receipt.stop_reason = "user_cancelled_system_dialog"
                    pc += 1
                    continue

                raise ValueError(f"Unexpected action identifier: {ident!r}")

        except PermissionError as exc:
            receipt.status = "blocked_error"
            receipt.error_code = str(exc)
            receipt.stop_reason = "permission_denied"
        except RuntimeError as exc:
            receipt.status = "blocked_error"
            receipt.error_code = str(exc)
            receipt.stop_reason = "runtime_blocked"

        receipt.query_calls = library.query_count
        return receipt


def _make_sample_photos(count: int, *, prefix: str = "IMG", start: int = 1) -> list[FakePhoto]:
    return [
        FakePhoto(
            local_id=f"LOCAL-ASSET-UUID-{prefix}-{i:04d}/L0/001",
            name=f"{prefix}_{i:04d}.HEIC",
            date_taken=f"2026-12-29T10:{i:02d}:00Z",
            file_size=1_500_000 + i * 1024,
            media_type="Image",
            secret_payload=f"SYNTH_SECRET_PIXELS_{prefix}_{i:04d}",
        )
        for i in range(start, start + count)
    ]


class TestPhoneShortcut(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="p03_shortcut_test_")
        self._old_media_root = os.environ.get("LOCAL_MEDIA_ROOT")
        os.environ["LOCAL_MEDIA_ROOT"] = self._tmp.name
        self.media_root = runtime_paths.local_media_root()
        self.assertEqual(self.media_root, Path(self._tmp.name).resolve())

    def tearDown(self) -> None:
        if self._old_media_root is None:
            os.environ.pop("LOCAL_MEDIA_ROOT", None)
        else:
            os.environ["LOCAL_MEDIA_ROOT"] = self._old_media_root
        self._tmp.cleanup()

    def _load_workflow(self) -> dict[str, Any]:
        self.assertTrue(PLIST_PATH.is_file(), f"缺少动作源文件: {PLIST_PATH}")
        raw = PLIST_PATH.read_bytes()
        parsed = plistlib.loads(raw)
        self.assertIsInstance(parsed, dict)
        return parsed

    def _make_library(
        self,
        cut_photos: list[FakePhoto] | None,
        *,
        other_photos: list[FakePhoto] | None = None,
        extra_duplicate_cut: list[FakePhoto] | None = None,
        permission: str = "authorized",
        enforce_unique_album: bool = False,
        on_query: Callable[[int, FakePhotoLibrary], None] | None = None,
    ) -> FakePhotoLibrary:
        albums: list[tuple[str, list[FakePhoto]]] = []
        if cut_photos is not None:
            albums.append((EXPECTED_ALBUM_NAME, list(cut_photos)))
        if extra_duplicate_cut is not None:
            albums.append((EXPECTED_ALBUM_NAME, list(extra_duplicate_cut)))
        if other_photos is not None:
            albums.append((OTHER_ALBUM_NAME, list(other_photos)))
        return FakePhotoLibrary(
            media_root=self.media_root,
            albums=albums,
            permission=permission,
            enforce_unique_album=enforce_unique_album,
            on_query=on_query,
        )

    def test_plist_format_and_system_validation(self) -> None:
        wf = self._load_workflow()

        # Round-trip to XML and binary plist (signing prerequisite).
        xml_bytes = plistlib.dumps(wf, fmt=plistlib.FMT_XML)
        bplist_bytes = plistlib.dumps(wf, fmt=plistlib.FMT_BINARY)
        self.assertEqual(plistlib.loads(xml_bytes), wf)
        self.assertEqual(plistlib.loads(bplist_bytes), wf)
        self.assertTrue(bplist_bytes.startswith(b"bplist00"))

        # Run macOS plutil -lint whenever available.
        plutil = shutil.which("plutil")
        if plutil:
            proc = subprocess.run([plutil, "-lint", str(PLIST_PATH)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # Required top-level Apple Shortcuts keys and tight input contract.
        required_top = {
            "WFWorkflowActions",
            "WFWorkflowClientVersion",
            "WFWorkflowMinimumClientVersion",
            "WFWorkflowMinimumClientVersionString",
            "WFWorkflowIcon",
            "WFWorkflowInputContentItemClasses",
            "WFWorkflowOutputContentItemClasses",
            "WFWorkflowTypes",
            "WFWorkflowImportQuestions",
            "WFWorkflowHasShortcutInputVariables",
            "WFQuickActionSurfaces",
        }
        self.assertTrue(required_top.issubset(wf.keys()), f"Missing top keys: {required_top - set(wf.keys())}")
        self.assertEqual(wf["WFWorkflowInputContentItemClasses"], ["WFStringContentItem"])
        self.assertEqual(wf["WFWorkflowOutputContentItemClasses"], [])
        self.assertEqual(wf["WFWorkflowTypes"], [])
        self.assertTrue(wf["WFWorkflowHasShortcutInputVariables"])

    def test_actions_are_native_balanced_and_m08_contract_aligned(self) -> None:
        wf = self._load_workflow()
        actions = wf["WFWorkflowActions"]
        self.assertGreater(len(actions), 15)

        # Header comment exposes shortcut name and input contract for M08 consumers.
        first_action = actions[0]
        self.assertEqual(first_action["WFWorkflowActionIdentifier"], "is.workflow.actions.comment")
        header_text = first_action["WFWorkflowActionParameters"]["WFCommentActionText"]
        self.assertIn(EXPECTED_SHORTCUT_NAME, header_text)
        self.assertIn("cutExpectedCount", header_text)
        self.assertIn(EXPECTED_ALBUM_NAME, header_text)

        seen_uuids: set[str] = set()
        seen_vars: set[str] = set()
        stack: list[tuple[str, str, int]] = []  # (ident, gid, last_mode)
        filter_photos_indices: list[int] = []
        delete_indices: list[int] = []
        cancelable_alert_indices: list[int] = []

        def check_refs(obj: Any, inside_repeat: bool) -> None:
            if isinstance(obj, dict):
                if obj.get("Type") == "ActionOutput":
                    self.assertIn(obj["OutputUUID"], seen_uuids, f"Forward/unknown OutputUUID: {obj}")
                if obj.get("Type") == "Variable" and "VariableName" in obj:
                    vname = obj["VariableName"]
                    if vname in ("Repeat Item", "Repeat Index"):
                        self.assertTrue(inside_repeat, f"{vname} used outside repeat block")
                    else:
                        self.assertIn(vname, seen_vars, f"Forward/unknown VariableName: {vname}")
                for v in obj.values():
                    check_refs(v, inside_repeat)
            elif isinstance(obj, list):
                for item in obj:
                    check_refs(item, inside_repeat)

        for idx, action in enumerate(actions):
            ident = action["WFWorkflowActionIdentifier"]
            params = action.get("WFWorkflowActionParameters", {})
            self.assertNotIn(ident, FORBIDDEN_ACTIONS, f"Forbidden action found: {ident}")
            self.assertIn(ident, ALLOWED_NATIVE_ACTIONS, f"Non-allowlisted action found: {ident}")

            inside_repeat = any(s[0] == "is.workflow.actions.repeat.each" for s in stack)
            check_refs(params, inside_repeat)

            if ident in ("is.workflow.actions.conditional", "is.workflow.actions.repeat.each"):
                gid = params["GroupingIdentifier"]
                mode = params["WFControlFlowMode"]
                if mode == 0:
                    stack.append((ident, gid, 0))
                elif mode == 1:
                    self.assertEqual(ident, "is.workflow.actions.conditional")
                    self.assertTrue(stack and stack[-1][0] == ident and stack[-1][1] == gid and stack[-1][2] == 0)
                    stack[-1] = (ident, gid, 1)
                elif mode == 2:
                    self.assertTrue(stack and stack[-1][0] == ident and stack[-1][1] == gid)
                    stack.pop()
                else:
                    self.fail(f"Invalid WFControlFlowMode {mode} at action {idx}")

            if ident == "is.workflow.actions.filter.photos":
                filter_photos_indices.append(idx)
                templates = params["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"]
                self.assertEqual(len(templates), 1)
                self.assertEqual(templates[0]["Property"], "Album")
                self.assertEqual(templates[0]["Operator"], 4)
                self.assertEqual(templates[0]["Values"]["String"], EXPECTED_ALBUM_NAME)

            if ident == "is.workflow.actions.alert" and params.get("WFAlertActionCancelButtonShown") is True:
                cancelable_alert_indices.append(idx)

            if ident == "is.workflow.actions.deletephotos":
                delete_indices.append(idx)
                # Must be nested inside positive conditional gates (firstCount==expected, secondCount==expected, secondSig==firstSig).
                cond_depth = sum(1 for s in stack if s[0] == "is.workflow.actions.conditional" and s[2] == 0)
                self.assertGreaterEqual(cond_depth, 3, "deletephotos must sit inside all fail-closed equality gates")
                photos_param = params.get("photos", {})
                self.assertEqual(photos_param.get("WFSerializationType"), "WFTextTokenAttachment")
                self.assertEqual(photos_param["Value"].get("VariableName"), "secondPhotos")

            if "UUID" in params:
                uid = params["UUID"]
                self.assertNotIn(uid, seen_uuids, f"Duplicate UUID: {uid}")
                seen_uuids.add(uid)
            if ident == "is.workflow.actions.setvariable":
                seen_vars.add(params["WFVariableName"])

        self.assertEqual(stack, [], f"Unclosed control flow blocks: {stack}")
        self.assertEqual(len(filter_photos_indices), 2, "Must query album twice (initial + pre-delete re-check)")
        self.assertEqual(len(delete_indices), 1, "Must have exactly one deletephotos action")
        self.assertTrue(cancelable_alert_indices, "Must have a cancellable user confirmation alert before second check")
        self.assertLess(filter_photos_indices[0], cancelable_alert_indices[0])
        self.assertLess(cancelable_alert_indices[0], filter_photos_indices[1])
        self.assertLess(filter_photos_indices[1], delete_indices[0])

    def test_package_importability_rejects_renamed_unsigned_plist(self) -> None:
        # Per Q6 and unit scope, signed desk-cut.shortcut is not committed by this worker.
        self.assertFalse(
            SIGNED_SHORTCUT_PATH.exists(),
            "Unsigned or unverified desk-cut.shortcut must not be placed in repo by this unit",
        )
        raw_xml = PLIST_PATH.read_bytes()
        raw_binary = plistlib.dumps(plistlib.loads(raw_xml), fmt=plistlib.FMT_BINARY)

        # Renaming raw XML or binary plist to .shortcut MUST fail importability check.
        res_xml = inspect_shortcut_package(raw_xml)
        self.assertFalse(res_xml["importable_format"])
        self.assertFalse(res_xml["signed_envelope"])
        self.assertEqual(res_xml["reason"], "unsigned_xml_plist_not_importable")

        res_bin = inspect_shortcut_package(raw_binary)
        self.assertFalse(res_bin["importable_format"])
        self.assertFalse(res_bin["signed_envelope"])
        self.assertEqual(res_bin["reason"], "unsigned_binary_plist_not_importable")

        res_empty = inspect_shortcut_package(b"")
        self.assertFalse(res_empty["importable_format"])

        # Synthetic AEA1 header passes envelope check only (device trust still requires Mac signing + iPhone).
        res_signed = inspect_shortcut_package(b"AEA1\x00\x00\x00\x00synthetic-envelope")
        self.assertTrue(res_signed["importable_format"])
        self.assertTrue(res_signed["signed_envelope"])
        self.assertFalse(res_signed["trust_verified_on_device"])

    def test_exact_match_reaches_user_system_confirmation_and_only_deletes_verified_set(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        cut_photos = _make_sample_photos(3, prefix="CUT")
        good_photos = _make_sample_photos(2, prefix="GOOD")
        lib = self._make_library(cut_photos, other_photos=good_photos)

        receipt = interp.run("3", lib, confirm_pre_alert=True, confirm_system_delete=True)
        self.assertEqual(receipt.status, "confirmed_deleted")
        self.assertTrue(receipt.reached_delete_action)
        self.assertEqual(receipt.deleted_count, 3)
        self.assertEqual(receipt.query_calls, 2)
        self.assertEqual(lib.delete_prompts, [3])
        self.assertEqual(set(lib.deleted_ids), {p.local_id for p in cut_photos})
        # Other album is untouched.
        good_remaining = [items for title, items in lib.albums if title == OTHER_ALBUM_NAME][0]
        self.assertEqual(len(good_remaining), 2)

    def test_exact_match_user_cancel_pre_alert_deletes_nothing(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        lib = self._make_library(_make_sample_photos(3, prefix="CUT"))

        receipt = interp.run("3", lib, confirm_pre_alert=False, confirm_system_delete=True)
        self.assertEqual(receipt.status, "cancelled_pre_alert")
        self.assertFalse(receipt.reached_delete_action)
        self.assertEqual(receipt.deleted_count, 0)
        self.assertEqual(receipt.query_calls, 1)
        self.assertEqual(lib.deleted_ids, [])
        self.assertEqual(lib.delete_prompts, [])

    def test_exact_match_user_cancel_system_dialog_deletes_nothing(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        lib = self._make_library(_make_sample_photos(3, prefix="CUT"))

        receipt = interp.run("3", lib, confirm_pre_alert=True, confirm_system_delete=False)
        self.assertEqual(receipt.status, "cancelled_system_dialog")
        self.assertTrue(receipt.reached_delete_action)
        self.assertEqual(receipt.deleted_count, 0)
        self.assertEqual(receipt.query_calls, 2)
        self.assertEqual(lib.deleted_ids, [])
        self.assertEqual(lib.delete_prompts, [3])

    def test_fewer_by_one_or_syncing_stops_with_zero_deletions(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        lib = self._make_library(_make_sample_photos(4, prefix="SYNC"))

        receipt = interp.run("5", lib, confirm_pre_alert=True, confirm_system_delete=True)
        self.assertEqual(receipt.status, "stopped")
        self.assertFalse(receipt.reached_delete_action)
        self.assertEqual(receipt.deleted_count, 0)
        self.assertEqual(lib.deleted_ids, [])
        self.assertTrue(any("同步" in a["message"] for a in receipt.alerts_shown))

    def test_more_by_one_stops_with_zero_deletions(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        lib = self._make_library(_make_sample_photos(6, prefix="EXTRA"))

        receipt = interp.run("5", lib, confirm_pre_alert=True, confirm_system_delete=True)
        self.assertEqual(receipt.status, "stopped")
        self.assertFalse(receipt.reached_delete_action)
        self.assertEqual(receipt.deleted_count, 0)
        self.assertEqual(lib.deleted_ids, [])
        self.assertTrue(any("多于" in a["message"] for a in receipt.alerts_shown))

    def test_empty_and_missing_album_stop_with_zero_deletions(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)

        for label, photos in [("empty", []), ("missing", None)]:
            with self.subTest(case=label):
                lib = self._make_library(photos)
                receipt = interp.run("3", lib, confirm_pre_alert=True, confirm_system_delete=True)
                self.assertEqual(receipt.status, "stopped")
                self.assertFalse(receipt.reached_delete_action)
                self.assertEqual(receipt.deleted_count, 0)
                self.assertEqual(lib.deleted_ids, [])
                self.assertTrue(receipt.alerts_shown)

    def test_duplicate_album_names_stop_with_zero_deletions(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)

        # Case A: Library enforces unique album resolution -> immediate error stop.
        lib_strict = self._make_library(
            _make_sample_photos(3, prefix="DUPA"),
            extra_duplicate_cut=_make_sample_photos(2, prefix="DUPB"),
            enforce_unique_album=True,
        )
        r_strict = interp.run("3", lib_strict, confirm_pre_alert=True, confirm_system_delete=True)
        self.assertEqual(r_strict.status, "blocked_error")
        self.assertEqual(r_strict.error_code, "duplicate_target_album")
        self.assertFalse(r_strict.reached_delete_action)
        self.assertEqual(lib_strict.deleted_ids, [])

        # Case B: Merged query returns combined count (5 > 3) -> stopped by count check.
        lib_merged = self._make_library(
            _make_sample_photos(3, prefix="DUPA"),
            extra_duplicate_cut=_make_sample_photos(2, prefix="DUPB"),
            enforce_unique_album=False,
        )
        r_merged = interp.run("3", lib_merged, confirm_pre_alert=True, confirm_system_delete=True)
        self.assertEqual(r_merged.status, "stopped")
        self.assertFalse(r_merged.reached_delete_action)
        self.assertEqual(lib_merged.deleted_ids, [])

    def test_permission_denied_and_unreadable_stop_with_zero_deletions(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)

        for perm, expected_status in [("denied", "blocked_error"), ("limited_unreadable", "stopped")]:
            with self.subTest(permission=perm):
                lib = self._make_library(_make_sample_photos(3, prefix="PERM"), permission=perm)
                receipt = interp.run("3", lib, confirm_pre_alert=True, confirm_system_delete=True)
                self.assertEqual(receipt.status, expected_status)
                self.assertFalse(receipt.reached_delete_action)
                self.assertEqual(receipt.deleted_count, 0)
                self.assertEqual(lib.deleted_ids, [])

    def test_abnormal_inputs_stop_before_any_photo_query(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        bad_inputs = [
            None,
            "",
            "   ",
            "0",
            "-1",
            "-15",
            "01",
            "003",
            "3.5",
            "3.0",
            "abc",
            "3张",
            "3\n3",
            " 3 ",
            "1e2",
            '{"cutExpectedCount":3}',
            "3; rm -rf /",
        ]
        for raw in bad_inputs:
            with self.subTest(raw_input=raw):
                lib = self._make_library(_make_sample_photos(3, prefix="BADIN"))
                receipt = interp.run(raw, lib, confirm_pre_alert=True, confirm_system_delete=True)
                self.assertEqual(receipt.status, "stopped")
                self.assertFalse(receipt.reached_delete_action)
                self.assertEqual(receipt.deleted_count, 0)
                self.assertEqual(receipt.query_calls, 0, f"Bad input {raw!r} must not query Photos")
                self.assertEqual(lib.deleted_ids, [])
                self.assertTrue(receipt.alerts_shown)

    def test_album_count_changes_between_first_and_second_check_stops(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        initial = _make_sample_photos(3, prefix="MUTCNT")
        extra = _make_sample_photos(1, prefix="NEW", start=99)[0]

        def mutate_on_second(qnum: int, lib: FakePhotoLibrary) -> None:
            if qnum == 2:
                lib.albums[0][1].append(extra)

        lib = self._make_library(initial, on_query=mutate_on_second)
        receipt = interp.run("3", lib, confirm_pre_alert=True, confirm_system_delete=True)
        self.assertEqual(receipt.status, "stopped")
        self.assertEqual(receipt.query_calls, 2)
        self.assertFalse(receipt.reached_delete_action)
        self.assertEqual(receipt.deleted_count, 0)
        self.assertEqual(lib.deleted_ids, [])

    def test_album_same_count_swapped_photo_between_checks_stops(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        initial = _make_sample_photos(3, prefix="SWAP")
        replacement = _make_sample_photos(1, prefix="INTRUDER", start=50)[0]

        def swap_on_second(qnum: int, lib: FakePhotoLibrary) -> None:
            if qnum == 2:
                lib.albums[0][1][-1] = replacement

        lib = self._make_library(initial, on_query=swap_on_second)
        receipt = interp.run("3", lib, confirm_pre_alert=True, confirm_system_delete=True)
        self.assertEqual(receipt.status, "stopped")
        self.assertEqual(receipt.query_calls, 2)
        self.assertFalse(receipt.reached_delete_action)
        self.assertEqual(receipt.deleted_count, 0)
        self.assertEqual(lib.deleted_ids, [])
        self.assertTrue(any("变化" in a["message"] for a in receipt.alerts_shown))

    def test_negative_mutation_proves_interpreter_catches_weakened_plist(self) -> None:
        wf = self._load_workflow()
        # Mutate the regex pattern to accept "0" and verify the safety behavior breaks.
        broken = copy.deepcopy(wf)
        for action in broken["WFWorkflowActions"]:
            if action["WFWorkflowActionIdentifier"] == "is.workflow.actions.text.match":
                action["WFWorkflowActionParameters"]["WFMatchTextPattern"] = r"^[0-9]+$"
        interp_broken = ShortcutPlistInterpreter(broken)
        lib = self._make_library(_make_sample_photos(3, prefix="MUT"))
        r = interp_broken.run("0", lib)
        # Weakened regex passes guard 2, still blocked by guard 3 (>0) before querying Photos;
        # now also weaken guard 3 to >=0 and confirm it leaks into querying Photos (proving guards do real work).
        for action in broken["WFWorkflowActions"]:
            if action["WFWorkflowActionIdentifier"] == "is.workflow.actions.conditional":
                p = action["WFWorkflowActionParameters"]
                if p.get("WFCondition") == 2 and p.get("WFNumberValue") == "0":
                    p["WFCondition"] = 3  # >= 0
        interp_broken2 = ShortcutPlistInterpreter(broken)
        lib2 = self._make_library([])
        r2 = interp_broken2.run("0", lib2)
        self.assertGreater(r2.query_calls, 0, "Expected weakened plist to fail input guard")

    def test_logs_errors_tracebacks_and_receipts_never_leak_sensitive_info(self) -> None:
        wf = self._load_workflow()
        interp = ShortcutPlistInterpreter(wf)
        cut_photos = _make_sample_photos(3, prefix="PRIV")
        good_photos = _make_sample_photos(2, prefix="KEEP")

        forbidden_tokens = {
            EXPECTED_ALBUM_NAME,
            OTHER_ALBUM_NAME,
            "SYNTH_SECRET_PIXELS",
            "LOCAL-ASSET-UUID",
            "PRIV_0001.HEIC",
            "KEEP_0001.HEIC",
        }

        scenarios = [
            ("exact_ok", "3", self._make_library(cut_photos, other_photos=good_photos), True, True),
            ("cancel_pre", "3", self._make_library(cut_photos, other_photos=good_photos), False, True),
            ("cancel_sys", "3", self._make_library(cut_photos, other_photos=good_photos), True, False),
            ("fewer", "5", self._make_library(cut_photos, other_photos=good_photos), True, True),
            ("more", "2", self._make_library(cut_photos, other_photos=good_photos), True, True),
            ("empty", "3", self._make_library([]), True, True),
            ("bad_input", "-3", self._make_library(cut_photos), True, True),
            ("perm_denied", "3", self._make_library(cut_photos, permission="denied"), True, True),
            (
                "dup_strict",
                "3",
                self._make_library(cut_photos, extra_duplicate_cut=good_photos, enforce_unique_album=True),
                True,
                True,
            ),
        ]

        def scan_text(text: str) -> list[str]:
            return [tok for tok in forbidden_tokens if tok in text]

        # Negative self-check: scanner MUST catch an injected leak.
        self.assertTrue(scan_text(f"leak:{EXPECTED_ALBUM_NAME}"))
        self.assertTrue(scan_text("leak:LOCAL-ASSET-UUID-PRIV-0001/L0/001"))
        self.assertTrue(scan_text("leak:SYNTH_SECRET_PIXELS_PRIV_0001"))

        for name, raw_in, lib, pre_ok, sys_ok in scenarios:
            with self.subTest(scenario=name):
                receipt = interp.run(raw_in, lib, confirm_pre_alert=pre_ok, confirm_system_delete=sys_ok)
                blob_parts = [
                    str(receipt.to_sanitized_summary()),
                    "\n".join(receipt.trace_lines),
                    "\n".join(f"{a['title']}|{a['message']}" for a in receipt.alerts_shown),
                    str(receipt.error_code or ""),
                    traceback.format_exc(),
                ]
                combined = "\n".join(blob_parts)
                hits = scan_text(combined)
                self.assertEqual(hits, [], f"Sensitive info leaked in scenario {name}: {hits}")

    def test_install_guide_covers_required_sections_without_local_paths(self) -> None:
        self.assertTrue(INSTALL_DOC_PATH.is_file(), f"缺少安装说明: {INSTALL_DOC_PATH}")
        text = INSTALL_DOC_PATH.read_text(encoding="utf-8")
        self.assertGreater(len(text), 200)
        for required_phrase in [
            "desk-cut",
            "安装",
            "授权",
            "手动",
            "取消",
            "卸载",
            "未签名",
            "允许不经确认即删除",
            "最近删除",
            "建议删",
        ]:
            self.assertIn(required_phrase, text, f"安装说明缺少关键内容: {required_phrase}")
        self.assertNotIn("/Users/", text, "安装说明不得包含本机绝对路径")


if __name__ == "__main__":
    unittest.main()
