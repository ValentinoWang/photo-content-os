"""Build Concat on Linux and finish the arm64 app inside an isolated Mac directory."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from PIL import Image

from atomic_write import atomic_write_stream
from media import file_sha256, write_json_atomic, write_text_atomic
from ..interface import BackendError
from .concat_mcp import ConcatMCP
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord

TAG = "v0.2.14"
REPO_URL = "https://github.com/ValentinoWang/Concat.git"
REPO_BRANCH = "studio/v0.2.14"
PATCH = Path(__file__).with_name("concat-0.2.14.patch")
PATCH_DIGEST = "79b884f4afd55c64af7ec1e72a3250e1c3f48b0483dc04fec91036ab83b81c47"
EMBED_PATCH = Path(__file__).with_name("concat-embed.patch")
EMBED_PATCH_DIGEST = "f80aa29036f27de65a6b9fc27fcd779d8ee30a7399671ba44610efee39ec2092"
EMBED_COMBINED_DIGEST = "8b39c3cd63311ca901878f2eaa7d6aff243766f5f15be35e201801704b1f2a72"
COMMIT = "c23e7515888a1804dac0a39131d79a95d15dd45e"
PARENT_COMMIT = "ef21b1520bb72fd49f6db26191f80784f0ab491f"
REPO_ARCHIVE_NAME = "concat-repo.tar.gz"
FFMPEG_ARCHIVE_NAME = "ffmpeg-linux64.tar.xz"
INPUTS_DIRNAME = ".concat-build-inputs"
SKIA_LINUX_NAME = "skia-binaries-30669978c3f39a73e8a7-x86_64-unknown-linux-gnu-ganesh-gl-jpegd-jpege-pdf-vulkan.tar.gz"
SKIA_MACOS_NAME = "skia-binaries-30669978c3f39a73e8a7-aarch64-apple-darwin-ganesh-gl-jpegd-jpege-metal-pdf.tar.gz"
ORT_LINUX_NAME = "ort-x86_64-unknown-linux-gnu.tar.lzma2"
ORT_MACOS_NAME = "ort-aarch64-apple-darwin+coreml.tar.lzma2"
EXTRA_PREBUILTS = (
    (
        SKIA_LINUX_NAME,
        "https://github.com/rust-skia/skia-binaries/releases/download/0.157.0/" + SKIA_LINUX_NAME,
        6806962,
        "6e3dbc01dd725d31598513f24a3eb4cdd161eaf7530d355839f4447f01f94fbc",
    ),
    (
        SKIA_MACOS_NAME,
        "https://github.com/rust-skia/skia-binaries/releases/download/0.157.0/" + SKIA_MACOS_NAME,
        4966886,
        "808235933b0d522b1e6cc9c2a1899d040c276bda6a7c1d9d9e5ba2c6b79d1c44",
    ),
    (
        ORT_LINUX_NAME,
        "https://cdn.pyke.io/0/pyke:ort-rs/ms@1.28.0/x86_64-unknown-linux-gnu.tar.lzma2",
        10060013,
        "e454f710f8a49f53aa5b4ff51e3454ae1835777e431c6c35c5255ce6f205fd68",
    ),
    (
        ORT_MACOS_NAME,
        "https://cdn.pyke.io/0/pyke:ort-rs/ms@1.28.0/aarch64-apple-darwin+coreml.tar.lzma2",
        9239743,
        "6934874e2e953576d9c1db47ff1af39c62c4f4220dbe6f988e131f72879674c7",
    ),
)
DMG_DIGEST = "528de446a27c7933ab1109072c708a9cbcb66bcc93cc6f6a518e2e049ae84948"
DMG_SIZE = 85370903
DMG_URL = f"https://github.com/jub0t/Concat/releases/download/{TAG}/Concat-{TAG[1:]}-macos-arm64.dmg"
ROOT = Path.home() / ".photo-content-os/concat-build"
REMOTE = Path(__file__).with_name("concat_remote_build.sh").resolve()
RBOX = REMOTE.parents[3] / ".agents/skills/photo-remote-dev-box/scripts/rbox"
EVIDENCE_ROOT = Path.home() / ".photo-content-os/evidence"
_FIELDS = {
    "timeline_read": {"path", "readonly"},
    "media_relink": {"path", "clipId", "file"},
    "captions_import_srt": {"path", "file"},
    "captions_add": {"path", "captions"},
    "title_add": {"path", "style"},
}


def _run(*args, cwd=None, timeout=60):
    return subprocess.run(args, cwd=cwd, capture_output=True, check=True, timeout=timeout).stdout


def _patch_digest(profile: str) -> str:
    if profile == "embed":
        return EMBED_COMBINED_DIGEST
    if profile in ("quick", "release"):
        return PATCH_DIGEST
    raise BackendError("build_failed:profile")


def _require_profile_patches(profile: str) -> None:
    _require_digest(PATCH, PATCH_DIGEST, "patch")
    if profile == "embed":
        _require_digest(EMBED_PATCH, EMBED_PATCH_DIGEST, "embed_patch")
        try:
            combined = hashlib.sha256(PATCH.read_bytes() + EMBED_PATCH.read_bytes()).hexdigest()
        except OSError as exc:
            raise BackendError("build_failed:embed_patch_unreadable") from exc
        if combined != EMBED_COMBINED_DIGEST:
            raise BackendError("build_failed:embed_patch_mismatch")


def _pins(profile):
    if profile not in ("quick", "release", "embed"):
        raise BackendError("build_failed:profile")
    return {"commit": COMMIT, "patchDigest": _patch_digest(profile), "profile": profile,
            "target": "aarch64-apple-darwin", "minimumOS": "12.0", "rust": "1.95.0",
            "zig": "0.15.2", "ffmpeg": "8.1",
            "disabled": ["whisper-metal", "whisper-accelerate", "whisper-openmp",
                         "whisper-native", "whisper-blas", "bungee-os-log"]}


def _require_digest(path, expected, label):
    try:
        if path.is_symlink() or file_sha256(path) != expected:
            raise BackendError(f"build_failed:{label}_mismatch")
    except FileNotFoundError as exc:
        raise BackendError(f"build_failed:{label}_missing") from exc
    except OSError as exc:
        raise BackendError(f"build_failed:{label}_unreadable") from exc


def _unpack(package, folder, profile):
    """Never extract a remote pathname, link or device. Rebuild a private file table."""
    try:
        with tarfile.open(package, "r:gz") as archive:
            entries = {}
            for item in archive:
                if not item.isfile() or item.name in entries:
                    raise BackendError("build_failed:package_mismatch")
                entries[item.name] = item
            if "manifest.json" not in entries:
                raise BackendError("build_failed:manifest_missing")
            info = entries.pop("manifest.json")
            if info.size > 8 * 1024 * 1024:
                raise BackendError("build_failed:manifest_mismatch")
            manifest = json.load(archive.extractfile(info))
            if not isinstance(manifest, dict):
                raise BackendError("build_failed:manifest_mismatch")
            args, files = manifest.pop("args", None), manifest.pop("files", None)
            if (manifest != _pins(profile) or not isinstance(files, dict) or not files
                    or not isinstance(args, list) or not all(isinstance(a, str) for a in args)):
                raise BackendError("build_failed:manifest_mismatch")
            paths = {}
            for key, row in files.items():
                if (not isinstance(row, dict) or set(row) != {"name", "sha256"}
                        or not re.fullmatch(r"inputs/\d+\.(o|rlib|a)", str(row["name"]))):
                    raise BackendError("build_failed:manifest_mismatch")
                name = row["name"]
                if name not in entries:
                    raise BackendError("build_failed:input_missing")
                path = folder / Path(name).name
                with archive.extractfile(entries.pop(name)) as source, path.open("xb") as dest:
                    shutil.copyfileobj(source, dest)
                _require_digest(path, row["sha256"], "input")
                paths[key] = path
            if entries:
                raise BackendError("build_failed:package_mismatch")
            return args, paths
    except FileNotFoundError as exc:
        raise BackendError("build_failed:package_missing") from exc
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, BackendError):
            raise
        raise BackendError("build_failed:manifest_unreadable") from exc
    except (OSError, EOFError, tarfile.TarError) as exc:
        raise BackendError("build_failed:package_unreadable") from exc


def _compiler_runtime() -> tuple[Path, str]:
    try:
        resource_dir = _run("/usr/bin/clang", "--print-resource-dir", timeout=30).decode("utf-8").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise BackendError("build_failed:compiler_runtime:请先运行 xcode-select --install 安装命令行工具") from exc
    runtime = Path(resource_dir) / "lib/darwin/libclang_rt.osx.a"
    if not resource_dir or runtime.is_symlink() or not runtime.is_file():
        raise BackendError("build_failed:compiler_runtime:缺少 libclang_rt.osx.a，请先运行 xcode-select --install 安装命令行工具")
    return runtime, file_sha256(runtime)


def _link_args(args, paths, frameworks, output, *, runtime=None):
    # Only replay rustc's link options. In particular, never forward arbitrary output,
    # search paths, response files, plugin loads or driver options from a package.
    result = ["-arch", "arm64", "-mmacosx-version-min=12.0",
              "-Wl,-rpath,@executable_path/../Frameworks", "-Wl,-headerpad_max_install_names"]
    seen = set()
    stream = iter(args)
    if args.count("-o") != 1 or not any(p.suffix == ".o" for p in paths.values()):
        raise BackendError("build_failed:link_args")
    for arg in stream:
        if arg in ("-o", "-L", "-F", "-isysroot", "-arch", "-target"):
            if not next(stream, None):
                raise BackendError("build_failed:link_args")
            continue
        if arg.startswith(("-L", "-F", "-mmacosx-version-min=")):
            continue
        if arg in ("-framework", "-weak_framework", "-l"):
            name = next(stream, "")
            if not re.fullmatch(r"[\w.+-]+", name):
                raise BackendError("build_failed:link_args")
            if arg != "-l":
                result.extend([arg, name])
                continue
            arg += name
        key = arg.removeprefix("-Wl,-force_load,")
        if key in paths:
            seen.add(key)
            if key != arg:
                result.extend(["-Xlinker", "-force_load", "-Xlinker"])
            result.append(str(paths[key]))
        elif re.fullmatch(r"-l[\w.+-]+", arg):
            # dylibbundler keeps only versioned names in the official app.
            libs = list(frameworks.glob(f"lib{arg[2:]}.*.dylib"))
            if len(libs) > 1:
                raise BackendError("build_failed:ambiguous_library")
            result.append(str(libs[0]) if libs else arg)
        elif arg in {"-nodefaultlibs", "-lc++", "-Wl,-dead_strip", "-Wl,-no_compact_unwind",
                     "-Wl,-no_deduplicate", "-Wl,-force_load", "-Wl,-search_paths_first",
                     "-Wl,-no_warn_duplicate_libraries", "-Wl,-no_fixup_chains", "-dead_strip"}:
            result.append(arg)
        else:
            raise BackendError(f"build_failed:link_args:{arg}")
    if seen != paths.keys():
        raise BackendError("build_failed:unused_input")
    if runtime is not None:
        result.append(str(runtime))
    return [*result, "-o", str(output)]


def _copy_base(dmg, folder, app):
    _require_digest(dmg, DMG_DIGEST, "dmg")
    if dmg.stat().st_size != DMG_SIZE:
        raise BackendError("build_failed:dmg_mismatch")
    mount = folder / "mount"
    mount.mkdir()
    _run("/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, dmg)
    try:
        _run("/usr/bin/ditto", mount / "Concat.app", app)
    finally:
        _run("/usr/bin/hdiutil", "detach", mount)


def _receipt(app, digest):
    path = app.parent / "build.json"
    try:
        receipt = json.loads(path.read_bytes())
    except FileNotFoundError as exc:
        raise BackendError("build_failed:receipt_missing") from exc
    except (OSError, ValueError) as exc:
        raise BackendError("build_failed:receipt_unreadable") from exc
    if path.is_symlink() or not isinstance(receipt, dict):
        raise BackendError("build_failed:artifact_mismatch")
    actual = dict(receipt)
    runtime_digest = actual.pop("compilerRuntimeDigest", None)
    expected = {**_pins(receipt.get("profile")), "binaryDigest": digest, "dmgDigest": DMG_DIGEST}
    if actual != expected:
        raise BackendError("build_failed:artifact_mismatch")
    if runtime_digest is not None and not (
        isinstance(runtime_digest, str) and re.fullmatch(r"[0-9a-f]{64}", runtime_digest)
    ):
        raise BackendError("build_failed:artifact_mismatch")
    return receipt


def _cached(root, profile):
    folder = root / f"{profile}-{_patch_digest(profile)}"
    try:
        folder.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BackendError("build_failed:cache_unreadable") from exc
    app = folder / "Concat.app"
    if folder.is_symlink() or app.is_symlink():
        raise BackendError("build_failed:cache_mismatch")
    result = verify_build(app)
    if result["profile"] != profile:
        raise BackendError("build_failed:cache_mismatch")
    return result


def link_on_mac(package: Path, dmg: Path, isolatedRoot: Path = ROOT, *, profile="release") -> JsonRecord:
    """Publish only a signed, probed app. No paths into /Applications are used."""
    pins = _pins(profile)
    _require_profile_patches(profile)
    root = Path(isolatedRoot).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        folder = Path(temp)
        args, paths = _unpack(package, folder, profile)
        stage = folder / "stage"
        stage.mkdir()
        app = stage / "Concat.app"
        _copy_base(dmg, folder, app)
        binary = app / "Contents/MacOS/concat"
        frameworks = app / "Contents/Frameworks"
        if binary.resolve() != binary or not binary.is_file() or not frameworks.is_dir():
            raise BackendError("build_failed:layout")
        linked = folder / "concat"
        runtime, runtime_digest = _compiler_runtime()
        flags = _link_args(args, paths, frameworks, linked, runtime=runtime)
        start = time.monotonic()
        _run("/usr/bin/clang", *flags, timeout=600)
        print(f"clang seconds={time.monotonic() - start:.2f}", flush=True)
        linked.replace(binary)
        (binary.parent / "portable").mkdir(exist_ok=True)
        _run("/usr/bin/codesign", "--force", "--deep", "--sign", "-", app, timeout=180)
        write_json_atomic(stage / "build.json", {
            **pins,
            "binaryDigest": file_sha256(binary),
            "dmgDigest": DMG_DIGEST,
            "compilerRuntimeDigest": runtime_digest,
        })
        result = verify_build(app)
        destination = root / f"{profile}-{_patch_digest(profile)}"
        stage.rename(destination)
        return {**result, "app": str(destination / app.name)}


def _git_env() -> JsonRecord:
    return {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
    }


def _parse_deps_lock(text: str, name: str) -> tuple[str, str]:
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if parts[0] != name:
            continue
        if len(parts) < 3 or not parts[1].startswith("https://") or not re.fullmatch(r"[0-9a-f]{64}", parts[2]):
            raise BackendError(f"build_failed:deps_lock_mismatch:{name}")
        return parts[1], parts[2]
    raise BackendError(f"build_failed:deps_lock_missing:{name}")


def _verify_bare_repo(bare: Path) -> tuple[str, str]:
    env = _git_env()
    try:
        head = subprocess.run(
            ["git", "--git-dir", str(bare), "rev-parse", "HEAD"],
            env=env, capture_output=True, check=True, timeout=60, text=True,
        ).stdout.strip()
        parent = subprocess.run(
            ["git", "--git-dir", str(bare), "rev-parse", "HEAD^"],
            env=env, capture_output=True, check=True, timeout=60, text=True,
        ).stdout.strip()
        diff_bytes = subprocess.run(
            ["git", "--git-dir", str(bare), "diff", "--no-color", "--abbrev=7", "HEAD^", "HEAD", "--", "src"],
            env=env, capture_output=True, check=True, timeout=60,
        ).stdout
        deps_text = subprocess.run(
            ["git", "--git-dir", str(bare), "show", "HEAD:scripts/ci/deps.lock"],
            env=env, capture_output=True, check=True, timeout=60, text=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackendError("build_failed:repo_mismatch") from exc
    normalized = b"\n".join(b"" if line == b" " else line for line in diff_bytes.split(b"\n"))
    if head != COMMIT or parent != PARENT_COMMIT or hashlib.sha256(normalized).hexdigest() != PATCH_DIGEST:
        raise BackendError("build_failed:repo_mismatch")
    return _parse_deps_lock(deps_text, "ffmpeg-linux64")


def _safe_extract_tar(archive_path: Path, dest: Path) -> None:
    with tarfile.open(archive_path, "r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            parts = PurePosixPath(member.name).parts
            if not parts or member.name.startswith("/") or ".." in parts:
                raise BackendError("build_failed:repo_mismatch")
            if not (member.isfile() or member.isdir()):
                raise BackendError("build_failed:repo_mismatch")
        extra = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
        archive.extractall(dest, members=members, **extra)


def _verify_repo_archive(archive: Path) -> tuple[str, str]:
    try:
        if archive.is_symlink() or not archive.is_file():
            raise BackendError("build_failed:repo_mismatch")
        with tempfile.TemporaryDirectory() as temp:
            bare = Path(temp) / "repo.git"
            bare.mkdir()
            _safe_extract_tar(archive, bare)
            return _verify_bare_repo(bare)
    except BackendError:
        raise
    except (OSError, EOFError, tarfile.TarError) as exc:
        raise BackendError("build_failed:repo_unreadable") from exc


def _pack_bare_repo(bare: Path, destination: Path) -> None:
    with atomic_write_stream(destination, binary=True) as handle:
        with tarfile.open(fileobj=handle, mode="w:gz", compresslevel=1) as archive:
            for entry in sorted(bare.rglob("*")):
                archive.add(entry, arcname=entry.relative_to(bare).as_posix(), recursive=False)
    os.chmod(destination, 0o644)


def _download_verified(
    url: str,
    destination: Path,
    expected_sha: str,
    label: str,
    *,
    expected_size: int | None = None,
    timeout: int = 600,
) -> None:
    if not url.startswith("https://") or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise BackendError(f"build_failed:{label}_invalid_spec")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp) / destination.name
        result = subprocess.run(
            ["/usr/bin/curl", "-qfsSL", "--proto", "=https", "--proto-redir", "=https",
             "--retry", "5", "--retry-delay", "5", "--retry-all-errors",
             "--connect-timeout", "30", "--max-time", str(timeout),
             "--output", str(staged), url],
            capture_output=True, timeout=timeout + 30, check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
            reason = detail[-1] if detail else f"exit_{result.returncode}"
            raise BackendError(f"build_failed:{label}_download:{reason}")
        if expected_size is not None and staged.stat().st_size != expected_size:
            raise BackendError(f"build_failed:{label}_mismatch:{destination.name}")
        _require_digest(staged, expected_sha, label)
        os.chmod(staged, 0o644)
        with staged.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(staged, destination)


def _prepare_sources(root: Path) -> JsonRecord:
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    repo_archive = root / REPO_ARCHIVE_NAME
    try:
        repo_archive.lstat()
        has_repo = True
    except FileNotFoundError:
        has_repo = False
    except OSError as exc:
        raise BackendError("build_failed:repo_unreadable") from exc

    if has_repo:
        ffmpeg_url, ffmpeg_sha = _verify_repo_archive(repo_archive)
    else:
        with tempfile.TemporaryDirectory(dir=root) as temp:
            bare = Path(temp) / "repo.git"
            env = _git_env()
            last_error = ""
            for attempt in range(3):
                if bare.exists():
                    shutil.rmtree(bare)
                result = subprocess.run(
                    ["git", "-c", "credential.helper=", "clone", "--bare", "--single-branch",
                     "--depth", "2", "-b", REPO_BRANCH, REPO_URL, str(bare)],
                    env=env, capture_output=True, timeout=600, check=False,
                )
                if result.returncode == 0:
                    break
                lines = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
                last_error = lines[-1] if lines else f"exit_{result.returncode}"
                if attempt == 2:
                    raise BackendError(f"build_failed:repo_download:{last_error}")
                time.sleep(5)
            subprocess.run(
                ["git", "--git-dir", str(bare), "remote", "remove", "origin"],
                env=env, capture_output=True, check=True, timeout=60,
            )
            ffmpeg_url, ffmpeg_sha = _verify_bare_repo(bare)
            _pack_bare_repo(bare, repo_archive)

    ffmpeg_archive = root / FFMPEG_ARCHIVE_NAME
    try:
        ffmpeg_archive.lstat()
        has_ffmpeg = True
    except FileNotFoundError:
        has_ffmpeg = False
    except OSError as exc:
        raise BackendError("build_failed:ffmpeg_unreadable") from exc

    if has_ffmpeg:
        _require_digest(ffmpeg_archive, ffmpeg_sha, "ffmpeg")
    else:
        _download_verified(ffmpeg_url, ffmpeg_archive, ffmpeg_sha, "ffmpeg", timeout=600)

    extras: dict[str, tuple[Path, str]] = {}
    for name, url, expected_size, expected_sha in EXTRA_PREBUILTS:
        extra_path = root / name
        try:
            extra_path.lstat()
            has_extra = True
        except FileNotFoundError:
            has_extra = False
        except OSError as exc:
            raise BackendError(f"build_failed:prebuilt_unreadable:{name}") from exc
        if has_extra:
            if extra_path.is_symlink() or not extra_path.is_file() or extra_path.stat().st_size != expected_size:
                raise BackendError(f"build_failed:prebuilt_mismatch:{name}")
            try:
                _require_digest(extra_path, expected_sha, "prebuilt")
            except BackendError as exc:
                raise BackendError(f"build_failed:prebuilt_mismatch:{name}") from exc
        else:
            try:
                _download_verified(url, extra_path, expected_sha, "prebuilt",
                                   expected_size=expected_size, timeout=600)
            except BackendError as exc:
                raise BackendError(f"{exc}:{name}") from exc
        extras[name] = (extra_path, expected_sha)

    return {
        "repo": repo_archive,
        "repo_sha256": file_sha256(repo_archive),
        "ffmpeg": ffmpeg_archive,
        "ffmpeg_sha256": ffmpeg_sha,
        "extras": extras,
    }


def _stage_inputs(sources: JsonRecord, staging: Path) -> None:
    if staging.is_symlink():
        raise BackendError("build_failed:staging_invalid")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(mode=0o755)
    entries: list[tuple[str, Path, str]] = [
        (REPO_ARCHIVE_NAME, Path(sources["repo"]), str(sources["repo_sha256"])),
        (FFMPEG_ARCHIVE_NAME, Path(sources["ffmpeg"]), str(sources["ffmpeg_sha256"])),
    ]
    extras = sources.get("extras", {})
    if isinstance(extras, dict):
        for name, (path, digest) in extras.items():
            entries.append((name, Path(path), str(digest)))
    expected_names = {REPO_ARCHIVE_NAME, FFMPEG_ARCHIVE_NAME, *(item[0] for item in EXTRA_PREBUILTS)}
    actual_names = {name for name, _, _ in entries}
    if actual_names != expected_names:
        missing = sorted(expected_names - actual_names)
        extra = sorted(actual_names - expected_names)
        raise BackendError(f"build_failed:staging_mismatch:missing={missing}:extra={extra}")
    sum_lines = []
    for name, src_path, digest in sorted(entries, key=lambda row: row[0]):
        target = staging / name
        shutil.copyfile(src_path, target)
        os.chmod(target, 0o644)
        _require_digest(target, digest, "staging")
        sum_lines.append(f"{digest}  {name}")
    write_text_atomic(staging / "SHA256SUMS", "\n".join(sum_lines) + "\n", encoding="utf-8", mode=0o644)


def _remote(folder, profile, *, source_root=ROOT):
    sources = _prepare_sources(Path(source_root).resolve())
    project = REMOTE.parents[3]
    staging = project / INPUTS_DIRNAME
    if staging.is_symlink():
        raise BackendError("build_failed:staging_invalid")
    day = datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat()
    dest = EVIDENCE_ROOT / f"{day}-pdesk-concat" / profile
    transfer = dest / "transfer"
    if transfer.is_symlink():
        transfer.unlink()
    elif transfer.exists():
        shutil.rmtree(transfer)
    dest.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, RBOX_WORKLOAD="build", RBOX_HOST="auto", RBOX_TAIL="400")
    # hold keeps the same lease alive through pull. Only the build runs on Linux.
    steps = """
set -euo pipefail
bash "$1" run "$PWD" -- bash "$2" "$3" "$4" 2>&1 | tee "$5"
bash "$1" pull "$4"
"""
    log = folder / "remote.log"
    try:
        _stage_inputs(sources, staging)
        run = subprocess.run(
            ["bash", str(RBOX), "hold", "--", "bash", "-c", steps, "concat",
             str(RBOX), str(REMOTE.relative_to(project)), profile, str(transfer), str(log)],
            cwd=project, env=env, check=False, timeout=14400,
        )
    finally:
        if staging.exists() and not staging.is_symlink():
            shutil.rmtree(staging)
    if run.returncode != 0:
        detail = ""
        if log.is_file():
            detail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-40:])
        raise subprocess.CalledProcessError(
            run.returncode, run.args, stderr=detail.encode("utf-8") if detail else None
        )
    package = transfer / "link.tar.gz"
    matches = re.findall(r"(?m)^([0-9a-f]{64})  link\.tar\.gz\r?$",
                         log.read_text(encoding="utf-8", errors="replace"))
    if len(matches) != 1:
        raise BackendError("build_failed:package_digest")
    _require_digest(package, matches[0], "package")
    return package


def _package_paths(root: Path, profile: str) -> tuple[Path, Path]:
    stem = f"link-{profile}-{_patch_digest(profile)}"
    return root / f"{stem}.tar.gz", root / f"{stem}.sha256"


def _saved_package(root: Path, profile: str) -> Path | None:
    pkg_path, sha_path = _package_paths(root, profile)
    try:
        pkg_path.lstat()
        sha_path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return None
    if pkg_path.is_symlink() or not pkg_path.is_file() or sha_path.is_symlink() or not sha_path.is_file():
        return None
    try:
        line = sha_path.read_text(encoding="utf-8").strip()
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match or match.group(2) != pkg_path.name:
            return None
        if file_sha256(pkg_path) != match.group(1):
            return None
    except OSError:
        return None
    return pkg_path


def _save_package(root: Path, profile: str, source: Path) -> Path:
    pkg_path, sha_path = _package_paths(root, profile)
    digest = file_sha256(source)
    with atomic_write_stream(pkg_path, binary=True) as handle:
        with source.open("rb") as src:
            shutil.copyfileobj(src, handle)
    os.chmod(pkg_path, 0o644)
    write_text_atomic(sha_path, f"{digest}  {pkg_path.name}\n", encoding="utf-8", mode=0o644)
    for pattern in (f"link-{profile}-*.tar.gz", f"link-{profile}-*.sha256"):
        for old in root.glob(pattern):
            if old not in (pkg_path, sha_path) and not old.is_symlink():
                old.unlink(missing_ok=True)
    return pkg_path


def _delete_package(root: Path, profile: str) -> None:
    pkg_path, sha_path = _package_paths(root, profile)
    for path in (pkg_path, sha_path):
        if path.exists() and not path.is_symlink():
            path.unlink(missing_ok=True)


def _dmg_name(url: str = DMG_URL) -> str:
    name = PurePosixPath(urlsplit(url).path).name
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise BackendError("build_failed:dmg_invalid_spec")
    return name


def _ensure_dmg(root: Path, *, timeout: int = 600, max_attempts: int = 5) -> Path:
    """Reuse a verified local DMG or download with curl -C - resume before touching the devbox."""
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    name = _dmg_name(DMG_URL)
    dmg_path = root / name
    part_path = root / f"{name}.part"

    if not DMG_URL.startswith("https://") or not re.fullmatch(r"[0-9a-f]{64}", DMG_DIGEST):
        raise BackendError("build_failed:dmg_invalid_spec")

    try:
        st = dmg_path.lstat()
        has_dmg = True
    except FileNotFoundError:
        st = None
        has_dmg = False
    except OSError as exc:
        raise BackendError(f"build_failed:dmg_unreadable:{exc}") from exc

    if has_dmg and st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise BackendError("build_failed:dmg_invalid")
        if st.st_size == DMG_SIZE and file_sha256(dmg_path) == DMG_DIGEST:
            return dmg_path
        bad_stamp = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y%m%dT%H%M%S")
        bad_path = root / f"{name}.bad-{bad_stamp}"
        counter = 1
        while bad_path.exists() or bad_path.is_symlink():
            bad_path = root / f"{name}.bad-{bad_stamp}-{counter}"
            counter += 1
        dmg_path.rename(bad_path)

    last_reason = "unknown"
    for _attempt in range(max_attempts):
        if part_path.is_symlink():
            raise BackendError("build_failed:dmg_invalid")
        resuming = False
        if part_path.exists():
            if not part_path.is_file():
                raise BackendError("build_failed:dmg_invalid")
            current_size = part_path.stat().st_size
            if current_size > DMG_SIZE:
                part_path.unlink(missing_ok=True)
            elif current_size > 0:
                resuming = True

        cmd = [
            "/usr/bin/curl", "-qfsSL", "--proto", "=https", "--proto-redir", "=https",
            "--connect-timeout", "30", "--max-time", str(timeout),
            "-w", "\n%{http_code}",
        ]
        if resuming:
            cmd.extend(["-C", "-"])
        cmd.extend(["--output", str(part_path), DMG_URL])

        try:
            result = subprocess.run(cmd, capture_output=True, timeout=timeout + 30, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            last_reason = str(exc) or type(exc).__name__
            continue

        out_lines = (result.stdout or b"").decode("utf-8", errors="replace").strip().splitlines()
        http_code = out_lines[-1].strip() if out_lines and out_lines[-1].strip().isdigit() else ""

        # Server rejected resume (416 / curl exit 33) or restarted full body (200 with -C -):
        # never splice a corrupt file; discard .part and retry from byte 0.
        if resuming and (http_code == "416" or result.returncode == 33 or http_code == "200"):
            part_path.unlink(missing_ok=True)
            last_reason = f"resume_rejected:{http_code or result.returncode}"
            continue

        if result.returncode != 0:
            if http_code == "416":
                part_path.unlink(missing_ok=True)
            err_lines = (result.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
            last_reason = err_lines[-1] if err_lines else f"exit_{result.returncode}"
            if part_path.exists() and not part_path.is_symlink() and part_path.stat().st_size > DMG_SIZE:
                part_path.unlink(missing_ok=True)
            continue

        if not part_path.is_file() or part_path.is_symlink():
            last_reason = "missing_part"
            continue

        if part_path.stat().st_size != DMG_SIZE or file_sha256(part_path) != DMG_DIGEST:
            part_path.unlink(missing_ok=True)
            raise BackendError("build_failed:dmg_mismatch")

        os.chmod(part_path, 0o644)
        with part_path.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(part_path, dmg_path)
        return dmg_path

    raise BackendError(f"build_failed:dmg_download:{last_reason}")


def build_on_devbox(isolatedRoot: Path = ROOT, *, profile="release", link_only: bool = False) -> JsonRecord:
    """Reuse a verified build or saved link package, else build on devbox and link on Mac."""
    _pins(profile)
    _require_profile_patches(profile)
    root = Path(isolatedRoot).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if not link_only:
        cached = _cached(root, profile)
        if cached is not None:
            return cached
    package = _saved_package(root, profile)
    if package is None and link_only:
        raise BackendError("build_failed:no_package:还没有编好的包")
    dmg = _ensure_dmg(root)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        folder = Path(temp)
        if package is None:
            remote_pkg = _remote(folder, profile, source_root=root)
            package = _save_package(root, profile, remote_pkg)
        result = link_on_mac(package, dmg, root, profile=profile)
        _delete_package(root, profile)
        return result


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


def _clone_bundle(app: Path, copy_app: Path) -> None:
    if sys.platform == "darwin":
        result = subprocess.run(
            ["/bin/cp", "-c", "-pR", str(app), str(copy_app)],
            capture_output=True, check=False, timeout=180,
        )
        if result.returncode == 0:
            return
        if copy_app.exists() or copy_app.is_symlink():
            if copy_app.is_symlink():
                copy_app.unlink()
            else:
                shutil.rmtree(copy_app)
    shutil.copytree(app, copy_app, symlinks=True)


def _clear_dir_contents(folder: Path) -> None:
    for entry in list(folder.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            entry.unlink()
        else:
            shutil.rmtree(entry)


def verify_build(app: Path) -> JsonRecord:
    """Probe a disposable clone so portable recents never dirty the signed bundle."""
    stage = "binary"
    try:
        app = Path(app).resolve(strict=True)
        binary = app / "Contents/MacOS/concat"
        digest = file_sha256(binary)
        stage = "provenance"
        portable = binary.parent / "portable"
        if binary.resolve() != binary or portable.is_symlink() or not portable.is_dir():
            raise BackendError("build_failed:provenance")
        receipt = _receipt(app, digest)
        with tempfile.TemporaryDirectory(dir=app.parent) as temp:
            temp_root = Path(temp)
            copy_app = temp_root / app.name
            stage = "clone"
            _clone_bundle(app, copy_app)
            copy_binary = copy_app / "Contents/MacOS/concat"
            copy_portable = copy_binary.parent / "portable"
            if copy_binary.is_symlink() or copy_portable.is_symlink() or not copy_portable.is_dir():
                raise BackendError("build_failed:provenance")
            _clear_dir_contents(copy_portable)
            if file_sha256(copy_binary) != digest:
                raise BackendError("build_failed:binary_changed")
            stage = "signature"
            _run("/usr/bin/codesign", "--verify", "--deep", "--strict", copy_app, timeout=120)
            stage = "architecture"
            if "arm64" not in _architectures(copy_binary):
                raise BackendError("build_failed:architecture")
            stage = "version"
            if _run(str(copy_binary), "--version").strip() != b"concat 0.2.14":
                raise BackendError("build_failed:version")
            stage = "schema"
            schema = json.loads(_run(str(copy_binary), "--schema"))
            replies = schema["replies"]
            if schema["concat"] != TAG[1:] or not replies.get("project.snapshot") or (
                replies["project.snapshot"] != replies["project.get"]
            ):
                raise BackendError("missing_capability:project.snapshot")
            stage = "probe"
            _probe(copy_app, temp_root / "probe-work")
            if file_sha256(copy_binary) != digest or file_sha256(binary) != digest:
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


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["quick", "release", "embed"], default="release")
    parser.add_argument("--link-only", action="store_true")
    options = parser.parse_args()
    os.nice(12)
    try:
        print(json.dumps(build_on_devbox(profile=options.profile, link_only=options.link_only), ensure_ascii=False))
    except BackendError as error:
        if str(error).startswith("build_failed:no_package:"):
            print("还没有编好的包", file=sys.stderr)
            sys.exit(3)
        raise
    except subprocess.CalledProcessError as error:
        if error.stderr:
            print(error.stderr.decode(errors="replace"), file=sys.stderr)
        sys.exit(error.returncode)
