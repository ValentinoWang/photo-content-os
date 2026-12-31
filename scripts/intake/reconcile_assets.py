"""Read legacy manifests and their existing sidecars without rescanning or editing projects."""
from __future__ import annotations


import hashlib
import json
from pathlib import Path
from typing import Any
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonValue


if __package__ and "." in __package__:
    from .. import media
    from ..constants import ASSET_LIBRARY_INDEX_SHA256_PATTERN, DERIVED_DIR_NAMES
else:
    import media
    from constants import ASSET_LIBRARY_INDEX_SHA256_PATTERN, DERIVED_DIR_NAMES

from .asset_aliases import Alias, ReconcilePlan, _invalid, _reconcile

_LINKS = ("summaries", "prompts", "transcripts", "shots")


def _text(value: JsonValue) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise _invalid()
    return value


def _read(path: Path) -> tuple[JsonValue, str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise _invalid("找不到指定的清单。") from exc
    except OSError as exc:
        raise _invalid("无法读取指定的清单。") from exc
    try:
        return json.loads(raw), hashlib.sha256(raw).hexdigest()
    except ValueError as exc:
        raise _invalid("清单内容无法解析。") from exc


def _snapshot(snapshot) -> list[Alias]:
    if snapshot is None:
        return []
    if isinstance(snapshot, (str, Path)):
        snapshot, _ = _read(Path(snapshot))
    rows = snapshot.get("aliases") if isinstance(snapshot, dict) else snapshot
    if not isinstance(rows, list):
        raise _invalid()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("references"), dict):
            raise _invalid()
        for name in ("source", "assetId", "legacyId"):
            _text(row.get(name))
        if not ASSET_LIBRARY_INDEX_SHA256_PATTERN.fullmatch(_text(row.get("sha256"))):
            raise _invalid()
        ids = row.get("legacyIds")
        for values in [ids, *(row["references"].get(key) for key in _LINKS)]:
            if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values):
                raise _invalid()
        if row["legacyId"] not in ids:
            raise _invalid()
    return rows


def _references(project: Path, paths: dict[str, str]) -> dict[str, dict[str, list[str]]]:
    """Index by the recorded ID, never by the stem or a hash of the current path."""
    links = {key: {kind: [] for kind in _LINKS} for key in paths.values()}
    for kind, directory, suffix in (
        ("summaries", media.summaries_dir(project), ".summary.md"),
        ("prompts", media.prompts_dir(project), "-prompt.md"),
        ("transcripts", media.transcripts_dir(project), ".transcript.json"),
    ):
        if not media.path_inside(directory, project):
            raise _invalid()
        try:
            entries = sorted(directory.iterdir())
        except FileNotFoundError:
            continue
        for path in entries:
            if not path.name.endswith(suffix):
                continue
            stem = path.name.removesuffix(suffix)
            if kind == "transcripts":
                key = stem
            elif stem.startswith("asset-"):
                # Legacy IDs may contain dashes. Do not guess on overlapping prefixes.
                base = stem.removeprefix("asset-")
                matches = [base[:i] for i, char in enumerate(base) if char == "-" and base[:i] in links]
                if len(matches) > 1:
                    raise media.MediaIdentityError(409, "identity_ambiguous", "已有记录对应多份素材。")
                if not matches:
                    continue
                key = matches[0]
            else:
                continue
            if key in links:
                if not media.path_inside(path, project) or not path.is_file():
                    raise _invalid("已有的素材记录无法读取。")
                links[key][kind].append(media.relative_posix(path, project))

    shots = media.analysis_dir(project) / "shots/shots.json"
    if not media.path_inside(shots, project):
        raise _invalid()
    try:
        shots.stat()
    except FileNotFoundError:
        return links
    document, _ = _read(shots)
    if not isinstance(document, dict) or not isinstance(document.get("shots"), list):
        raise _invalid("选镜记录格式不正确。")
    for shot in document["shots"]:
        if not isinstance(shot, dict):
            raise _invalid()
        key = shot.get("media_id", shot.get("source_media_id"))
        if key is None:
            key = paths.get(_text(shot.get("source_relative_path")))
        if key is not None and _text(key) in links:
            links[key]["shots"].append(_text(shot.get("id")))
    return links


def _disposition(item: Alias, project: Path, relative: str) -> tuple[str, str]:
    path = project / relative
    lifecycle = media.lifecycle_for(path, project)
    if lifecycle in DERIVED_DIR_NAMES.values():
        return "exclude", lifecycle
    if item.get("lifecycle") in DERIVED_DIR_NAMES.values():
        return "exclude", item["lifecycle"]
    folders = {part.casefold() for part in Path(relative).parts[:-1]}
    if folders & {"80 精选副本", "精选副本", "project-selected"}:
        return "exclude", "selected_copy"
    if "final-output" in folders:
        return "exclude", "output"
    if (folders & {"additions", "增补"} or "additions" in (project.name, project.parent.name)
            or item.get("lifecycle") == "addition"):
        return "ambiguous", "addition"
    if (folders & {"外修", "external-edits", "edited"} or item.get("source_type") == "Wink输出"
            or item.get("lifecycle") == "external_edit"
            or "wink" in path.name.casefold() or "外修" in path.name):
        return "ambiguous", "external_edit"
    return "include", "original"


def _freeze(path: Path, plan: ReconcilePlan, report: Path | None) -> list[tuple]:
    project = path.parent.parent if path.parent.name == media.ANALYSIS_DIR else path.parent
    if report is not None and media.path_inside(report, project):
        raise _invalid("请把报告保存在素材目录之外。")
    if not media.path_inside(path, project):
        raise _invalid()
    document, digest = _read(path)
    if isinstance(document, list):
        document = {"items": document}
    if not isinstance(document, dict) or not isinstance(document.get("items"), list):
        raise _invalid()
    source = _text(document.get("source", project.name))
    plan["frozen"].append({"source": source, "sha256": digest})
    paths = {}
    for item in document["items"]:
        if not isinstance(item, dict):
            raise _invalid()
        relative = _text(item.get("relative_path"))
        if (relative.startswith("~") or Path(relative).is_absolute() or ".." in Path(relative).parts or "\\" in relative
                or Path(relative).as_posix() != relative or relative in paths):
            raise _invalid()
        paths[relative] = _text(item.get("media_id", item.get("id")))
    if len(set(paths.values())) != len(paths):
        raise _invalid("清单中的素材编号重复。")
    links = _references(project, paths)
    pending = []
    for item in document["items"]:
        relative = item["relative_path"]
        key = paths[relative]
        row = {"source": _text(item.get("source", source)), "legacyId": key,
               "relative_path": relative, "references": links[key]}
        group, reason = _disposition(item, project, relative)
        if group != "include":
            plan[group].append(dict(row, reason=reason))
            continue
        location = media.safe_project_file(project, relative, must_be_file=False)
        if location is None:
            raise _invalid()
        prior = item.get("assetId", media.stable_json_hash(["legacy", row["source"], key])[:32])
        expected = item.get("sha256")
        if expected is not None and not ASSET_LIBRARY_INDEX_SHA256_PATTERN.fullmatch(_text(expected)):
            raise _invalid()
        pending.append((row, location, _text(prior), expected))
    return pending


def freeze_legacy(manifests: list[Path], snapshot=None, *, report_dir: Path | None = None) -> ReconcilePlan:
    """Freeze exact input digests and legacy links, then hash originals via B02.

    Pass a previous plan, its aliases or its JSON path as snapshot. Without a
    report directory this has no writes. All returned paths are project-relative.
    """
    if not isinstance(manifests, (list, tuple)) or not manifests:
        raise _invalid("请选择要核对的清单。")
    plan: ReconcilePlan = {"frozen": [], "aliases": [], "include": [], "exclude": [], "ambiguous": []}
    try:
        previous = _snapshot(snapshot)
        if isinstance(report_dir, str):
            _text(report_dir)
        report = Path(report_dir).resolve() if report_dir is not None else None
        pending = []
        for path in sorted(Path(p).absolute() for p in manifests):
            pending.extend(_freeze(path, plan, report))
        plan["frozenDigest"] = media.stable_json_hash(plan["frozen"])
        current = []
        for row, location, prior, expected in pending:
            try:
                identity = media.media_identity(location, row["source"], priorId=prior)
            except media.MediaIdentityError as exc:
                cause = exc.__cause__
                if not isinstance(cause, OSError):
                    raise _invalid("无法读取清单里的素材。") from exc
                reason = "file_missing" if isinstance(cause, FileNotFoundError) else "file_unreadable"
                plan["ambiguous"].append(dict(row, reason=reason))
                continue
            row.update(identity, legacyIds=[row["legacyId"]])
            if expected is not None and expected != row["sha256"]:
                plan["ambiguous"].append(dict(row, reason="content_changed"))
            else:
                current.append(row)
        _reconcile(current, previous, plan)
    except (OSError, TypeError) as exc:
        raise _invalid("无法读取素材清单或关联记录。") from exc
    if report is not None:
        media.write_json_atomic(report / "reconcile-assets.json", plan, random_temp=True, cleanup="error")
    return plan
