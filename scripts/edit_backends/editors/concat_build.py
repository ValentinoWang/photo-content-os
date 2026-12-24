"""Build the pinned Concat fork without modifying the developer's checkout or installed app."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import tempfile
import time

from PIL import Image

from media import file_sha256, write_json_atomic, write_text_atomic
from ..interface import BackendError
from .concat_mcp import ConcatMCP

TAG = "v0.2.14"
COMMIT = "ef21b1520bb72fd49f6db26191f80784f0ab491f"
PATCH = Path(__file__).with_name("concat-0.2.14.patch")
PATCH_DIGEST = "79b884f4afd55c64af7ec1e72a3250e1c3f48b0483dc04fec91036ab83b81c47"
STUDIO_COMMIT = "c23e7515888a1804dac0a39131d79a95d15dd45e"
WORKFLOW = PATCH.with_name("studio-build.yml")
REPOSITORY = "ValentinoWang/Concat"
BRANCH = f"studio/{TAG}"
ARTIFACT = "Concat-macos-arm64"
_FIELDS = {
    "timeline_read": {"path", "readonly"},
    "media_relink": {"path", "clipId", "file"},
    "captions_import_srt": {"path", "file"},
    "captions_add": {"path", "captions"},
    "title_add": {"path", "style"},
}


def _run(*args, cwd=None, stdin=None, timeout=60, env=None):
    return subprocess.run(args, cwd=cwd, input=stdin, capture_output=True, check=True,
                          timeout=timeout, env=env).stdout


def _compile(source: Path, app: Path) -> None:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise BackendError("build_failed:architecture")
    target = source / "target"
    flags = ("--locked", "--target-dir", str(target), "-p", "concat")
    _run("cargo", "build", *flags, "--bin", "concat", cwd=source / "src", timeout=3600)
    contents = app / "Contents"
    (contents / "MacOS/portable").mkdir(parents=True)
    shutil.copy2(target / "debug/concat", contents / "MacOS/concat")
    with (contents / "Info.plist").open("xb") as stream:
        plistlib.dump({"CFBundleName": "Concat", "CFBundleExecutable": "concat",
                       "CFBundlePackageType": "APPL", "CFBundleIdentifier": "local.studio.concat",
                       "CFBundleShortVersionString": TAG[1:], "CFBundleVersion": TAG[1:]}, stream)


def _patched_copy(checkout: Path, patchDigest: str, root: Path, *, branch=False) -> Path:
    stage = "patch_read"
    try:
        patch = PATCH.read_bytes()
        if patchDigest != PATCH_DIGEST or hashlib.sha256(patch).hexdigest() != PATCH_DIGEST:
            raise BackendError("build_failed:patch_digest")
        stage = "source"
        repo = Path(checkout).resolve(strict=True)
        root = root.resolve()
        if root.is_relative_to(repo) or repo.is_relative_to(root):
            raise BackendError("build_failed:overlap")
        stage = "checkout"
        (repo / ".git").stat()
        ref = f"refs/tags/{TAG}"
        actual = _run("git", "--no-replace-objects", "rev-parse", "--verify", ref + "^{commit}",
                      cwd=repo).decode().strip()
        if actual != COMMIT:
            raise BackendError("build_failed:commit")
        stage = "destination"
        if branch:
            root.mkdir(parents=True)
            source = root
        else:
            root.mkdir(parents=True, exist_ok=True)
            source = Path(tempfile.mkdtemp(prefix="concat-", dir=root)) / "checkout"
        stage = "copy"
        _run("git", "clone", "--no-local", "--depth=1", "--single-branch", "--branch", TAG,
             "--", str(repo), str(source), timeout=300)
        if _run("git", "rev-parse", "HEAD", cwd=source).decode().strip() != COMMIT:
            raise BackendError("build_failed:commit")
        stage = "apply"
        _run("git", "apply", "--index", "-", cwd=source, stdin=patch)
        return source
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        if stage == "source" and isinstance(exc, FileNotFoundError):
            stage = "source_missing"
        elif stage == "source" and isinstance(exc, PermissionError):
            stage = "source_unreadable"
        raise BackendError(f"build_failed:{stage}") from exc


def prepare_studio_branch(checkout: Path, destination: Path) -> str:
    """Create a fresh shallow fork checkout and a reproducible, local-only commit."""
    source = _patched_copy(checkout, PATCH_DIGEST, Path(destination), branch=True)
    stage = "workflow"
    try:
        workflow = Path(".github/workflows") / WORKFLOW.name
        (source / workflow).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(WORKFLOW, source / workflow)
        stage = "branch"
        _run("git", "remote", "set-url", "origin", f"https://github.com/{REPOSITORY}.git", cwd=source)
        _run("git", "switch", "-c", BRANCH, cwd=source)
        _run("git", "add", "--", str(workflow), cwd=source)
        # Derive both dates from the pinned parent so the same inputs produce the same SHA.
        date = _run("git", "show", "-s", "--format=%cI", "HEAD", cwd=source).decode().strip()
        env = os.environ.copy()
        for role in ("AUTHOR", "COMMITTER"):
            env[f"GIT_{role}_NAME"] = "Studio Build"
            env[f"GIT_{role}_EMAIL"] = "ValentinoWang@users.noreply.github.com"
            env[f"GIT_{role}_DATE"] = date
        _run("git", "commit", "-m", f"Build Concat {TAG} for Studio on macOS arm64",
             cwd=source, env=env)
        return _run("git", "rev-parse", "HEAD", cwd=source).decode().strip()
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise BackendError(f"build_failed:{stage}") from exc


def build_concat(checkout: Path, tag: str, patchDigest: str, isolatedRoot: Path) -> dict:
    """Build in a new subdirectory of isolatedRoot. Never reuse an earlier executable."""
    if tag != TAG:
        raise BackendError("build_failed:tag")
    source = _patched_copy(checkout, patchDigest, Path(isolatedRoot))
    app = source.parent / "Concat.app"
    stage = "compile"
    try:
        _compile(source, app)
        stage = "provenance"
        write_json_atomic(app / "Contents/build.json", {
            "commit": COMMIT, "patchDigest": patchDigest,
            "binaryDigest": file_sha256(app / "Contents/MacOS/concat"),
        })
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise BackendError(f"build_failed:{stage}") from exc
    return verify_build(app)


def _check_run(run_id: int) -> None:
    expected = {"databaseId": run_id, "headSha": STUDIO_COMMIT, "headBranch": BRANCH,
                "event": "push", "workflowName": "Studio macOS arm64"}
    try:
        data = _run("gh", "run", "view", str(run_id), "--repo", REPOSITORY,
                    "--json", ",".join([*expected, "status", "conclusion"]))
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackendError("build_failed:run_unavailable") from exc
    try:
        run = json.loads(data)
    except ValueError as exc:
        raise BackendError("build_failed:run_unreadable") from exc
    if not isinstance(run, dict) or not expected.keys() <= run.keys():
        raise BackendError("build_failed:run_unreadable")
    if any(run[key] != value for key, value in expected.items()):
        raise BackendError("build_failed:run_mismatch")
    if run.get("status") in ("queued", "requested", "waiting", "pending", "in_progress"):
        raise BackendError("build_failed:run_pending")
    if run.get("status") != "completed" or run.get("conclusion") not in (
        "success", "failure", "cancelled", "timed_out", "neutral",
        "action_required", "skipped", "stale", "startup_failure",
    ):
        raise BackendError("build_failed:run_unreadable")
    if run["conclusion"] != "success":
        raise BackendError("build_failed:run_failed")


def _studio_receipt(app: Path, digest: str, run_id: int | None = None) -> dict:
    # The digest covers the signed executable. Keep the receipt outside the sealed app.
    path = app.parent / "build.json"
    try:
        receipt = json.loads(path.read_bytes())
    except FileNotFoundError as exc:
        raise BackendError("build_failed:receipt_missing") from exc
    except (OSError, ValueError) as exc:
        raise BackendError("build_failed:receipt_unreadable") from exc
    if not isinstance(receipt, dict) or type(receipt.get("runId")) is not int or receipt["runId"] <= 0:
        raise BackendError("build_failed:receipt_unreadable")
    if path.is_symlink() or receipt != {
        "commit": STUDIO_COMMIT, "patchDigest": PATCH_DIGEST,
        "binaryDigest": digest, "runId": run_id if run_id is not None else receipt["runId"],
    }:
        raise BackendError("build_failed:artifact_mismatch")
    return receipt


def fetch_build(run_id: int | str, isolatedRoot: Path) -> dict:
    """Fetch exactly one successful Studio push, then probe the isolated executable."""
    token = str(run_id)
    if not token.isascii() or not token.isdecimal() or token.startswith("0") or len(token) > 20:
        raise BackendError("build_failed:run_id")
    _check_run(int(token))
    stage = "patch_read"
    try:
        if file_sha256(PATCH) != PATCH_DIGEST:
            raise BackendError("build_failed:patch_digest")
        stage = "destination"
        root = Path(isolatedRoot).resolve()
        root.mkdir(parents=True, exist_ok=True)
        with ExitStack() as cleanup:
            folder = Path(tempfile.mkdtemp(prefix=f"concat-{token}-", dir=root))
            cleanup.callback(shutil.rmtree, folder, ignore_errors=True)
            stage = "download"
            _run("gh", "run", "download", token, "--repo", REPOSITORY, "--name", ARTIFACT,
                 "--dir", str(folder), timeout=600)
            stage = "binary"
            app = folder / "Concat.app"
            binary = app / "Contents/MacOS/concat"
            if binary.resolve() != binary or (app / "Contents/build.json").exists():
                raise BackendError("build_failed:artifact_mismatch")
            _studio_receipt(app, file_sha256(binary), int(token))
            # Actions' ZIP transport drops executable modes and empty directories.
            stage = "layout"
            binary.chmod(0o755)
            (binary.parent / "portable").mkdir(exist_ok=True)
            result = verify_build(app)
            cleanup.pop_all()
            return result
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackendError(f"build_failed:{stage}") from exc


def _architectures(binary: Path) -> list[str]:
    return _run("/usr/bin/lipo", "-archs", str(binary)).decode().split()


def _check_catalogue(mcp: ConcatMCP) -> None:
    result = mcp._request("tools/list", {}, deadline=time.monotonic() + 15, label="tools/list")
    tools = {entry["name"]: entry["inputSchema"]["properties"] for entry in result["tools"]
             if entry["name"] in _FIELDS}
    for name, expected in _FIELDS.items():
        if not expected.issubset(tools.get(name, {})):
            raise BackendError(f"missing_capability:{name}")
    if tools["timeline_read"]["readonly"].get("type") != "boolean":
        raise BackendError("missing_capability:timeline_read")


def _probe(app: Path, root: Path) -> None:
    """Import, replace and save. A snapshot must still work after closing the session."""
    project = root / "probe"
    subtitle = root / "probe.srt"
    write_text_atomic(subtitle, "1\n00:00:00,000 --> 00:00:01,000\n字幕验证\n", encoding="utf-8")
    # Two distinct stills, generated entirely inside the disposable project root.
    first, second = root / "first.png", root / "second.png"
    for path, color in ((first, "red"), (second, "blue")):
        Image.new("RGB", (64, 64), color).save(path)
    with ConcatMCP(app, root, root / "probe.jsonl") as mcp:
        _check_catalogue(mcp)
        state = mcp.call("project_create", {"location": str(root), "name": project.name,
                         "video": {"width": 640, "height": 360, "rateNum": 30, "rateDen": 1}})

        def call(name, **kwargs):
            return mcp.call(name, {"path": str(project), **kwargs})

        track = state["timeline"]["tracks"][0]["id"]
        media = call("media_import", file=str(first))["createdId"]
        clip = call("clip_add", mediaId=media, trackId=track, start=0)["createdId"]
        call("media_relink", clipId=clip, file=str(second))
        call("captions_import_srt", file=str(subtitle))
        call("project_save")
        call("project_close", save=False)

        def saved_files():
            return {p.name: file_sha256(p) for p in project.iterdir() if p.is_file()}

        before = saved_files()
        if not {"concat.json", "project.concat"} <= before.keys():
            raise BackendError("missing_capability:project_save")
        snapshot = call("timeline_read", readonly=True)
        if saved_files() != before:
            raise BackendError("missing_capability:readonly")
        clips = snapshot["timeline"]["clips"]
        linked = {row["id"] for row in snapshot["media"] if row["path"] == str(second)}
        if not any(row.get("id") == clip and row.get("media") in linked for row in clips):
            raise BackendError("missing_capability:relink_readback")
        if not any(row.get("text") == "字幕验证" for row in clips):
            raise BackendError("missing_capability:caption_readback")


def verify_build(app: Path) -> dict:
    """Probe the executable inside the isolated app bundle, never an installed fallback."""
    stage = "binary"
    try:
        app = Path(app).resolve(strict=True)
        binary = app / "Contents/MacOS/concat"
        digest = file_sha256(binary)
        stage = "provenance"
        portable = binary.parent / "portable"
        if binary.resolve() != binary or portable.is_symlink() or not portable.is_dir():
            raise BackendError("build_failed:provenance")
        if (app.parent / "build.json").is_file():
            receipt = _studio_receipt(app, digest)
        else:
            receipt = json.loads((app / "Contents/build.json").read_bytes())
            if receipt != {"commit": COMMIT, "patchDigest": PATCH_DIGEST, "binaryDigest": digest}:
                raise BackendError("build_failed:provenance")
        stage = "architecture"
        if "arm64" not in _architectures(binary):
            raise BackendError("build_failed:architecture")
        stage = "version"
        if _run(str(binary), "--version").strip() != b"concat 0.2.14":
            raise BackendError("build_failed:version")
        stage = "schema"
        schema = json.loads(_run(str(binary), "--schema"))
        replies = schema["replies"]
        if schema["concat"] != TAG[1:] or not replies.get("project.snapshot") or (
            replies["project.snapshot"] != replies["project.get"]
        ):
            raise BackendError("missing_capability:project.snapshot")
        stage = "probe"
        with tempfile.TemporaryDirectory(dir=app.parent) as temp:
            _probe(app, Path(temp))
        if file_sha256(binary) != digest:
            raise BackendError("build_failed:binary_changed")
    except BackendError as exc:
        if stage == "probe" and not str(exc).startswith("missing_capability:"):
            raise BackendError("missing_capability:mcp") from exc
        raise
    except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError,
            AttributeError, IndexError) as exc:
        code = "missing_capability" if stage in {"schema", "probe"} else "build_failed"
        raise BackendError(f"{code}:{stage}") from exc
    return {**receipt, "capabilities": [*_FIELDS, "project.snapshot"], "app": str(app)}
