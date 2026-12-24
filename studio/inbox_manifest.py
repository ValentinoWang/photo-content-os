"""Read the current inbox manifest within an absolute workspace."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import threading
import uuid
import zipfile
from datetime import date
from pathlib import Path
from time import monotonic

from studio.desk import jobs
from studio.desk.sessions import DeskError
from studio.constants import INBOX_MANIFEST_RELATIVE_PATH
from scripts.media import read_json_object, stable_json_hash, write_bytes_atomic, write_json_atomic
from scripts.runtime_paths import local_media_root


class InboxManifestError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def read_inbox_manifest(workspace: Path) -> tuple[dict, str]:
    workspace = Path(workspace)
    if not workspace.is_absolute():
        raise InboxManifestError("path_invalid")
    try:
        root = workspace.resolve()
        path = (root / INBOX_MANIFEST_RELATIVE_PATH).resolve()
        path.relative_to(root)
    except (ValueError, RuntimeError) as exc:
        raise InboxManifestError("path_invalid") from exc
    except OSError as exc:
        raise InboxManifestError("read_failed") from exc
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise InboxManifestError("missing") from exc
    except OSError as exc:
        raise InboxManifestError("read_failed") from exc
    try:
        manifest = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise InboxManifestError("malformed_json") from exc
    if not isinstance(manifest, dict):
        raise InboxManifestError("malformed_root")
    return manifest, hashlib.sha256(raw).hexdigest()


# The scan and private metadata stay on the workstation. Return only the batch view.
_scan_lock = threading.Lock()


def _cache(name: str) -> Path:
    from media_ops.scan_media_manifest import staging_root
    path = staging_root() / name
    if Path(name).name != name or path.resolve() != path:
        raise ValueError("暂存区读不到")
    return path


def _read(name):
    try:
        return read_json_object(_cache(name), error=ValueError)
    except ValueError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            return None
        raise


def load_scan(scan_id: str) -> dict | None:
    if not re.fullmatch("[a-f0-9]{64}", scan_id):
        raise ValueError("这次整理已失效")
    return _read(scan_id + ".json")


def _thumbnail(row: dict, generate: bool) -> str | None:
    if not row.get("sha256") or row["media_type"] == "metadata":
        return None
    target = _cache(row["sha256"] + ".jpg")
    try:
        with target.open("rb") as handle:
            data = handle.read(128*1024 + 1)
    except FileNotFoundError:
        if not generate:
            return None
        path = Path(row["absolute_path"])
        try:
            if row["media_type"] == "image":
                from PIL import Image, ImageOps
                with Image.open(path) as photo:
                    photo.thumbnail((160, 160))
                    output = io.BytesIO()
                    ImageOps.exif_transpose(photo).convert("RGB").save(output, "JPEG", quality=78)
                    data = output.getvalue()
            else:
                data = subprocess.run(
                    ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                     "-i", str(path), "-frames:v", "1", "-vf", "scale=160:160:force_original_aspect_ratio=decrease",
                     "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"],
                    check=True, capture_output=True, timeout=12).stdout
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        write_bytes_atomic(target, data, random_temp=True)
    if data.startswith(b"\xff\xd8") and len(data) <= 128*1024:
        return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
    return None


def _project_plan(scan_id, manifest, label, places, *, generate=False, observer=None):
    from intake.plan_inbox_batches import plan_batches
    rows = {row["media_id"]: row for row in manifest["items"]}
    plan = plan_batches(manifest, manifest_sha256=stable_json_hash(manifest))

    def project(entry):
        items = [rows[key] for key in entry["media_ids"]]
        members = [r["assetId"] for r in items]
        groups = {}
        representatives = {}
        for row in items:
            key = row.get("group_id", row["assetId"])
            group = groups.setdefault(key, {"members": [], "kind": row["media_type"]})
            group["members"].append(row["assetId"])
            if row.get("live_photo_role") == "still":
                group["kind"] = "image"
            if row.get("live_photo_status") == "missing_motion":
                group["warning"] = "缺动的那半"
            if row["media_type"] != "metadata" and (key not in representatives or row.get("live_photo_role") == "still"):
                representatives[key] = row
        thumbnails = []
        for row in list(representatives.values())[:4]:
            if observer and observer.cancelled():
                break
            image = _thumbnail(row, generate)
            if image:
                thumbnails.append(image)
        return {"id": stable_json_hash(sorted(members)), "members": members, "groups": list(groups.values()),
                "place": next((i["place"] for i in items if i.get("place")), ""),
                "note": next((i["note"] for i in items if i.get("note")), ""),
                "start": entry.get("captured_at_start"), "end": entry.get("captured_at_end"),
                "dateOnly": any(i.get("timeSource") == "manual" and not i.get("captured_at") for i in items),
                "thumbnails": thumbnails}

    batches = [project(entry) for entry in plan["batches"]]
    pending = [project(entry) for entry in plan["pending_items"]]
    return {"scanId": scan_id, "sourceLabel": label, "batches": batches, "pending": pending,
            "places": places, "counts": {"total": sum(len(b["groups"]) for b in batches + pending),
            "files": len(rows), "batches": len(batches), "pending": len(pending),
            **({"incomplete": True} if manifest.get("incomplete") else {}),
            "disconnected": manifest["disconnected"], "placeholders": manifest["placeholders"]}}


def _edit(manifest, batch, changes, places):
    if batch is None:
        raise DeskError(409, "stale_batch", "这批有变化，请重新分批。")
    updates = {}
    if "capturedDate" in changes:
        try:
            day = date.fromisoformat(changes["capturedDate"])
        except ValueError as exc:
            raise DeskError(422, "invalid_date", "请检查拍摄日期。") from exc
        updates.update(captured_local=day.isoformat() + "T00:00:00", captured_at=None, timeSource="manual")
    if "placeOrEvent" in changes:
        updates["place"] = changes["placeOrEvent"].strip()
    if "note" in changes:
        updates["note"] = changes["note"].strip()
    selected = set(batch["members"])
    for item in manifest["items"]:
        if item["assetId"] in selected:
            item.update(updates)
    if updates.get("place"):
        places[:] = list(dict.fromkeys([updates["place"], *places]))[:100]
        write_json_atomic(_cache("places.json"), {"places": places}, random_temp=True)


def _source(folder):
    from media_ops.scan_media_manifest import staging_root
    from studio.settings.folders import FolderError
    if folder.is_relative_to(staging_root()) or local_media_root().is_relative_to(folder):
        raise FolderError()
    info = folder.stat()
    return stable_json_hash([str(folder), info.st_dev, info.st_ino])


def _places():
    memory = _read("places.json")
    places = memory["places"] if memory is not None else []
    if not isinstance(places, list) or not all(isinstance(place, str) for place in places):
        raise ValueError("保存的地点读不到")
    return places


def _label(folder):
    return folder.parts[2] if folder.parts[1] == "Volumes" else folder.name


def _saved(scan_id, folder, batch_id=None, **changes):
    with _scan_lock:
        manifest = load_scan(scan_id)
        if manifest is None:
            raise DeskError(409, "stale_batch", "这批有变化，请重新分批。")
        places = _places()
        label = _label(folder)
        if batch_id:
            current = _project_plan(scan_id, manifest, label, places)
            batch = next((b for b in current["batches"] + current["pending"] if b["id"] == batch_id), None)
            _edit(manifest, batch, changes, places)
            write_json_atomic(_cache(scan_id + ".json"), manifest, random_temp=True)
    return _project_plan(scan_id, manifest, label, places)


def _scan(folder, scan_id, observer=None):
    from media_ops.scan_media_manifest import scan_folder as scan, _restore
    previous = load_scan(scan_id)
    manifest = scan(folder, source=scan_id, previous=previous, observer=observer)
    stopped = observer and observer.cancelled(force=True)
    if not stopped and not manifest["items"] and manifest["placeholders"] and not manifest["disconnected"]:
        raise DeskError(422, "placeholder", "素材还没下载。请先下载到电脑，再选这个文件夹。")
    # Never hold the metadata lock during hashing, probing or thumbnail generation.
    if not stopped and not (manifest["disconnected"] and previous):
        _project_plan(scan_id, manifest, _label(folder), [], generate=True, observer=observer)
    if (observer and observer.cancelled(force=True)) or manifest["disconnected"]:
        manifest["incomplete"] = True
        if previous:
            read = {i["relative_path"] for i in manifest["items"]}
            manifest["items"].extend(i for i in previous["items"] if i["relative_path"] not in read)
    with _scan_lock:
        latest = load_scan(scan_id)
        if latest:
            _restore(manifest["items"], latest)
        write_json_atomic(_cache(scan_id + ".json"), manifest, random_temp=True)
    return manifest


def scan_folder(app, folderRef: str, *, batchId=None, refresh=True, **changes):
    from studio.settings.folders import resolve_folder
    folder = resolve_folder(app, folderRef)
    scan_id = _source(folder)
    if not batchId and (refresh or load_scan(scan_id) is None):
        _scan(folder, scan_id)
    return _saved(scan_id, folder, batchId, **changes)


class _Scan:
    """One worker per source. The desk ledger owns state, the staging area owns media facts."""

    def __init__(self, app, folder, scan_id, job_id):
        self.app, self.folder, self.scan_id, self.job_id = app, folder, scan_id, job_id
        self.parts = _cache(scan_id + ".parts")
        self.owner = dict(folder=str(folder), pid=os.getpid())
        self.total = self.count = self.size = 0
        self.next_update = 0
        self.stopped = False
        self.first_chunk = True

    def receipt(self, state, detail=""):
        step = f"看过 {self.count} 个，共 {self.total} 个" + detail
        return jobs.start_job(self.app, "footage", self.scan_id, self.job_id, jobId=self.job_id,
                              owner=self.owner, stepReceipt=dict(state=state, step=step, resumable=True))

    def checkpoints(self):
        saved = {}
        for path in self.parts.glob("*.json"):
            if path.is_symlink():
                raise ValueError("暂存区读不到")
            part = read_json_object(path, error=ValueError)
            saved[part["source"]] = part["items"]
        return saved

    def begin(self, total):
        self.total = total
        self.receipt("running")

    def cancelled(self, force=False, detail=""):
        now = monotonic()
        if not self.stopped and (force or now >= self.next_update):
            self.next_update = now + .4
            self.stopped = self.receipt("running", detail)["state"] == "stopping"
        return self.stopped

    def progress(self, offset):
        from media_ops.scan_media_manifest import ScanStopped
        percent = min(100, offset * 100 / max(1, self.size))
        detail = f"，这个文件已读 {percent:.1f}%（{offset // 1048576} MB）"
        if self.cancelled(force=self.first_chunk and offset < self.size, detail=detail):
            raise ScanStopped()
        self.first_chunk = False

    def complete(self, rel, rows, cached):
        if not cached:
            write_json_atomic(self.parts / (stable_json_hash(rel) + ".json"),
                              {"source": rel, "items": rows}, random_temp=True)
        self.count += 1
        self.first_chunk = True

    def run(self):
        from media import MediaIdentityError
        state = "failed"
        try:
            manifest = _scan(self.folder, self.scan_id, self)
            for path in self.parts.glob("*.json"):
                path.unlink()
            state = "stopped" if self.stopped else "interrupted" if manifest["disconnected"] else "done"
        except (DeskError, MediaIdentityError) as exc:
            self.owner["error"] = [exc.status, exc.code, str(exc)]
        except PermissionError:
            self.owner["error"] = [403, "folder_denied", "没有读取文件夹的权限。"]
        except Exception:
            logging.getLogger(__name__).exception("Inbox scan failed")
            self.owner["error"] = [503, "scan_failed", "新素材没读到，原来的文件没有动。"]
        finally:
            with _launch_lock:
                self.app._inbox_workers.pop(self.scan_id, None)
                self.receipt(state)


_launch_lock = threading.RLock()


def _launch(app, folder, scan_id, *, job_id=None, key=None):
    with _launch_lock:
        active = vars(app).setdefault("_inbox_workers", {})
        if scan_id in active:
            return jobs.show_job(app, active[scan_id])
        if job_id:
            jobs._begin(app, job_id)
        else:
            job_id = "scan-" + stable_json_hash([scan_id, key or uuid.uuid4().hex])
            try:
                return jobs.show_job(app, job_id)
            except jobs.JobError as exc:
                if exc.code != "job_missing":
                    raise
        worker = _Scan(app, folder, scan_id, job_id)
        view = worker.receipt("running")
        active[scan_id] = job_id
        try:
            threading.Thread(target=worker.run, name="inbox-scan", daemon=True).start()
        except RuntimeError:
            active.pop(scan_id)
            worker.receipt("failed")
            raise jobs.JobError("worker_unavailable", 503)
        return view


def _resume(app, record):
    from studio.settings.folders import _inspect, FolderError
    folder = _inspect(Path(record["owner"]["folder"]), app.store.state_dir).path
    if _source(folder) != record["inputRevision"]:
        raise FolderError()
    return _launch(app, folder, record["inputRevision"], job_id=record["jobId"])


def _dispatch(app, op, value):
    from studio.settings.folders import resolve_folder
    args = {k: v for k, v in value.items() if k not in ("key", "revision")}
    job_id = args.pop("jobId", None)
    batch_id = args.pop("batchId", None)
    if job_id:
        record = jobs._lookup(app, job_id)
        if record["kind"] != "footage":
            raise jobs.JobError("job_missing", 404)
        if op == "footage.job":
            actions = {"show": jobs.show_job, "stop": jobs.stop_job, "resume": jobs.resume_job}
            return 200, actions[args["action"]](app, job_id)
        owner = record["owner"]
        if record["state"] == "failed" and "error" in owner:
            raise DeskError(*owner["error"])
        plan = _saved(record["inputRevision"], Path(owner["folder"]), batch_id, **args)
        if record["state"] in ("stopped", "interrupted"):
            plan["counts"]["incomplete"] = True
        return 200, plan
    folder = resolve_folder(app, args.pop("folderRef"))
    scan_id = _source(folder)
    if op == "footage.add" and not batch_id:
        return 202, _launch(app, folder, scan_id, key=value.get("key"))
    return 200, _saved(scan_id, folder, batch_id, **args)


def _footage(ctx, op, value):
    from media import MediaIdentityError
    try:
        status, data = _dispatch(ctx.app, op, value)
        return status, {"ok": True, "data": data}
    except jobs.JobError as exc:
        return exc.http_status, {"ok": False, "error": {"code": exc.code, "message": "读取任务暂时不能用。"}}
    except (DeskError, MediaIdentityError) as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读取文件夹的权限。"}}
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.SubprocessError):
        return 503, {"ok": False, "error": {"code": "scan_failed", "message": "新素材没读到，原来的文件没有动。"}}


def footage_bindings():
    jobs.register_resumer("footage", _resume)
    text = {"type": "string", "minLength": 1}
    edits = {"batchId": text, "placeOrEvent": {"type": "string", "maxLength": 120},
             "note": {"type": "string", "maxLength": 1000}, "capturedDate": {"type": "string", "format": "date"}}

    def success(*names):
        return {"type": "object", "required": ["ok", "data"], "properties": {
            "ok": {"const": True}, "data": {"type": "object", "required": list(names)}}}

    job = success("jobId", "state", "step", "resumable")
    plan = success("scanId", "batches", "pending", "counts")
    for op in ("footage.add", "footage.list", "footage.job"):
        fields = {"jobId": text, "key": text, "revision": {"type": ["integer", "string"]}}
        params = {"type": "object", "additionalProperties": False, "properties": fields}
        responses = {code: {"type": "object", "required": ["ok", "error"],
                            "properties": {"ok": {"const": False}}}
                     for code in ("403", "404", "409", "422", "503")}
        if op == "footage.job":
            fields["action"] = {"enum": ["show", "stop", "resume"]}
            params["required"] = ["jobId", "action"]
            responses["200"] = job
        else:
            fields["folderRef"] = text
            params["oneOf"] = [{"required": ["folderRef"]}, {"required": ["jobId"]}]
            responses["200"] = plan
        if op == "footage.add":
            fields.update(edits)
            params["dependentRequired"] = {k: ["batchId"] for k in (*edits, "jobId") if k != "batchId"}
            responses["202"] = job
        yield {
            "op": op, "authorization": "agent", "cost": False,
            "stoppable": op == "footage.add", "resumable": op == "footage.add",
            "parameters": params, "responses": responses,
        }, _footage
