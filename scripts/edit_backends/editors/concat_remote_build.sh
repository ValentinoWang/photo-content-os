#!/usr/bin/env bash
# Linux only. The cc entry point runs synchronously, before rustc removes its .o files.
set -euo pipefail

if [[ $1 == collect ]]; then
  shift
  exec python3 - "$@" <<'PY'
import hashlib, io, json, os, shlex, sys, tarfile
from pathlib import Path

args = []
for arg in sys.argv[1:]:
    if arg.startswith("@"):
        args.extend(shlex.split(Path(arg[1:]).read_text()))
    else:
        args.append(arg)
if args.count("-o") != 1:
    sys.exit("expected one rustc output")
out = args.index("-o") + 1
output = Path(args[out])
if not output.name.startswith("concat-"):
    sys.exit(f"unexpected target {output.name}")

def options(flag):
    for i, arg in enumerate(args):
        if arg == flag:
            yield args[i+1]
        elif arg.startswith(flag):
            yield arg[len(flag):]

# Native archives may be referenced only by -l. Do not ship Linux system libraries.
search = [Path(p) for p in options("-L")]
inputs = {}
for name in options("-l"):
    for folder in search:
        lib = folder / f"lib{name}.a"
        if lib.is_file():
            inputs["-l" + name] = lib
            break
for i, arg in enumerate(args):
    if i == out:
        continue
    value = arg.split(",")[-1] if arg.startswith("-Wl,") else arg
    if value.endswith((".o", ".a", ".rlib")) or Path(value).is_file():
        inputs[value] = Path(value)
if not any(p.suffix == ".o" for p in inputs.values()):
    sys.exit("missing object inputs")

manifest = dict(commit=os.environ["CONCAT_COMMIT"], patchDigest=os.environ["CONCAT_PATCH"],
                profile=os.environ["CONCAT_PROFILE"], target="aarch64-apple-darwin",
                minimumOS="12.0", rust=os.environ["CONCAT_RUST"], zig=os.environ["CONCAT_ZIG"],
                ffmpeg="8.1", disabled=["whisper-metal", "whisper-accelerate", "whisper-openmp",
                                        "whisper-native", "whisper-blas", "bungee-os-log"],
                args=args, files={})
with tarfile.open(os.environ["CONCAT_PACKAGE"], "x:gz", compresslevel=1) as tar:
    for index, (key, source) in enumerate(inputs.items()):
        member = f"inputs/{index}{source.suffix}"
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024*1024), b""):
                digest.update(chunk)
            stream.seek(0)
            info = tarfile.TarInfo(member)
            info.size = source.stat().st_size
            tar.addfile(info, stream)
        manifest["files"][key] = {"name": member, "sha256": digest.hexdigest()}
    data = json.dumps(manifest, ensure_ascii=False).encode()
    info = tarfile.TarInfo("manifest.json")
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))
output.write_bytes(b"link on Mac\n")
PY
fi

profile=$1
dest=$2
[[ "$profile" == release || "$profile" == quick || "$profile" == embed ]]
cargo_profile=$profile
[[ "$profile" == embed ]] && cargo_profile=release
[[ $(uname -sm) == "Linux x86_64" ]]
BUILD_STARTED_AT=$SECONDS
BUILD_TOTAL_TIMEOUT=${CONCAT_BUILD_TOTAL_TIMEOUT:-5400}
DOWNLOAD_STEP_TIMEOUT=${CONCAT_DOWNLOAD_STEP_TIMEOUT:-300}
DOWNLOAD_TOTAL_BUDGET=${CONCAT_DOWNLOAD_TOTAL_BUDGET:-900}
CARGO_HEARTBEAT_SECONDS=${CONCAT_CARGO_HEARTBEAT_SECONDS:-60}
DOWNLOAD_STARTED_AT=""
STEP_TIMEOUT=$DOWNLOAD_STEP_TIMEOUT
ACTIVE_HB_PID=""
DISK_MIN_FILE=""

RUSTUP_INIT_SHA=20a06e644b0d9bd2fbdbfd52d42540bdde820ea7df86e92e533c073da0cdd43c
RUST_MANIFEST_SHA=821ff14e4c4a1cbe1e8915f35aff0a3fbbdf8d293ad48ab8f31e3b0440c581f9
ZIG_SHA=02aa270f183da276e5b5920b1dac44a63f1a49e55050ebde3aecc9eb82f93239

log_ts() {
  local ts
  ts=$(TZ=Asia/Taipei date +%H:%M:%S 2>/dev/null || date +%H:%M:%S)
  printf '%s %s\n' "$ts" "$*"
}

file_bytes() {
  if [[ -f "$1" ]]; then
    stat -c %s "$1" 2>/dev/null || wc -c < "$1" | tr -d ' '
  else
    printf '0'
  fi
}

dir_bytes() {
  if [[ -d "$1" ]]; then
    du -sb "$1" 2>/dev/null | awk '{print $1}' || printf '0'
  else
    printf '0'
  fi
}

format_size() {
  local bytes=$1
  if (( bytes >= 1048576 )); then
    printf '%d MB' $(( (bytes + 524288) / 1048576 ))
  elif (( bytes >= 1024 )); then
    printf '%d KB' $(( (bytes + 512) / 1024 ))
  else
    printf '%d B' "$bytes"
  fi
}

calc_download_step_timeout() {
  local label=$1 url=${2:-"-"}
  if [[ -z "$DOWNLOAD_STARTED_AT" ]]; then
    DOWNLOAD_STARTED_AT=$SECONDS
  fi
  local remaining=$(( DOWNLOAD_TOTAL_BUDGET - (SECONDS - DOWNLOAD_STARTED_AT) ))
  if (( remaining <= 0 )); then
    log_ts "下载总时限已到（${DOWNLOAD_TOTAL_BUDGET}s）：步骤=${label}，地址=${url}，已下=0 B" >&2
    exit 1
  fi
  if (( remaining < DOWNLOAD_STEP_TIMEOUT )); then
    STEP_TIMEOUT=$remaining
  else
    STEP_TIMEOUT=$DOWNLOAD_STEP_TIMEOUT
  fi
}

cleanup_work() {
  if [[ -n "$ACTIVE_HB_PID" ]]; then
    kill "$ACTIVE_HB_PID" 2>/dev/null || true
    wait "$ACTIVE_HB_PID" 2>/dev/null || true
    ACTIVE_HB_PID=""
  fi
  rm -rf -- "$work"
}

disk_free_gb() {
  local target=${1:-${work:-.}}
  local kb
  kb=$(df -Pk "$target" 2>/dev/null | awk 'NR==2 {print $4}' || true)
  if [[ "$kb" =~ ^[0-9]+$ ]]; then
    printf '%d' $(( kb / 1048576 ))
  fi
}

record_min_disk_gb() {
  local gb=$1
  [[ "$gb" =~ ^[0-9]+$ && -n "${DISK_MIN_FILE:-}" ]] || return 0
  local prev=""
  if [[ -r "$DISK_MIN_FILE" ]]; then
    prev=$(cat "$DISK_MIN_FILE" 2>/dev/null || true)
  fi
  if [[ ! "$prev" =~ ^[0-9]+$ ]] || (( gb < prev )); then
    local tmp="${DISK_MIN_FILE}.tmp.$$"
    printf '%s\n' "$gb" > "$tmp" 2>/dev/null && mv -f "$tmp" "$DISK_MIN_FILE" 2>/dev/null || rm -f "$tmp" 2>/dev/null || true
  fi
}

run_cargo_with_heartbeat() {
  local label=$1 logfile=$2
  shift 2
  local remaining=$(( BUILD_TOTAL_TIMEOUT - (SECONDS - BUILD_STARTED_AT) ))
  if (( remaining <= 0 )); then
    log_ts "远端编译总时限已到（${BUILD_TOTAL_TIMEOUT}s）：步骤=${label}" >&2
    exit 1
  fi
  log_ts "开始${label}（总剩余时限 ${remaining}s）"
  : > "$logfile"
  (
    sleep_pid=""
    trap '[[ -n "$sleep_pid" ]] && kill "$sleep_pid" 2>/dev/null || true; exit 0' TERM
    while true; do
      sleep "$CARGO_HEARTBEAT_SECONDS" &
      sleep_pid=$!
      wait "$sleep_pid" || break
      sleep_pid=""
      local pkg
      pkg=$(grep -E '^[[:space:]]*(Compiling|Downloading|Checking|Building|Running) ' "$logfile" 2>/dev/null | tail -n 1 | sed 's/^[[:space:]]*//' || true)
      if [[ -z "$pkg" ]]; then
        pkg="等待输出"
      fi
      local free_gb disk_note
      free_gb=$(disk_free_gb)
      if [[ -n "$free_gb" ]]; then
        record_min_disk_gb "$free_gb"
        disk_note="，磁盘还剩 ${free_gb} GB"
      else
        disk_note="，磁盘还剩 没量到"
      fi
      log_ts "${label}进行中：${pkg}${disk_note}"
    done
  ) &
  ACTIVE_HB_PID=$!
  local rc=0
  set +e
  timeout "$remaining" "$@" 2>&1 | tee "$logfile"
  rc=${PIPESTATUS[0]}
  set -e
  kill "$ACTIVE_HB_PID" 2>/dev/null || true
  wait "$ACTIVE_HB_PID" 2>/dev/null || true
  ACTIVE_HB_PID=""
  if (( rc == 124 )); then
    log_ts "${label}超时（超过远端编译总时限 ${BUILD_TOTAL_TIMEOUT}s）" >&2
    return 1
  fi
  if (( rc != 0 )); then
    log_ts "${label}失败（退出码 ${rc}）" >&2
    return "$rc"
  fi
  log_ts "完成${label}"
}

script=$(realpath "$0")
patch=$(dirname "$script")/concat-0.2.14.patch
embed_patch=$(dirname "$script")/concat-embed.patch
repo_root=$(realpath "$(dirname "$script")/../../..")
work=$(mktemp -d)
DISK_MIN_FILE="$work/disk-min-gb"
trap cleanup_work EXIT
log_ts "检查机器资源与补丁"
cpus=$(nproc)
mem_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
free_kb=$(df -Pk "$work" | awk 'NR==2 {print $4}')
if (( cpus < 8 || mem_kb < 15000000 || free_kb < 20971520 )); then
  log_ts "requires 8 CPUs, 16 GB RAM and 20 GiB free; got ${cpus} CPUs, $(( mem_kb / 1048576 )) GB RAM, $(( free_kb / 1048576 )) GiB free" >&2
  exit 75
fi
record_min_disk_gb "$(( free_kb / 1048576 ))"
export CONCAT_COMMIT=c23e7515888a1804dac0a39131d79a95d15dd45e
export CONCAT_BASE_PATCH=79b884f4afd55c64af7ec1e72a3250e1c3f48b0483dc04fec91036ab83b81c47
export CONCAT_EMBED_PATCH=cd800c78f0d2f89e313da9637669aec2fd8bfe3e942b4ea9c3c0a1218e629d10
if [[ "$profile" == embed ]]; then
  export CONCAT_PATCH=c685e59cc691b032e8d0e26d63f1859065b86b2f94cfa40fd439fb1ebad6d673
else
  export CONCAT_PATCH=$CONCAT_BASE_PATCH
fi
export CONCAT_PROFILE=$profile CONCAT_PACKAGE="$work/link.tar.gz"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0
printf '%s  %s\n' "$CONCAT_BASE_PATCH" "$patch" | sha256sum -c -
if [[ "$profile" == embed ]]; then
  printf '%s  %s\n' "$CONCAT_EMBED_PATCH" "$embed_patch" | sha256sum -c -
  combined_digest=$(cat "$patch" "$embed_patch" | sha256sum | awk '{print $1}')
  test "$combined_digest" = "$CONCAT_PATCH"
fi

SKIA_LINUX_NAME=skia-binaries-30669978c3f39a73e8a7-x86_64-unknown-linux-gnu-ganesh-gl-jpegd-jpege-pdf-vulkan.tar.gz
SKIA_LINUX_SHA=6e3dbc01dd725d31598513f24a3eb4cdd161eaf7530d355839f4447f01f94fbc
SKIA_MACOS_NAME=skia-binaries-30669978c3f39a73e8a7-aarch64-apple-darwin-ganesh-gl-jpegd-jpege-metal-pdf.tar.gz
SKIA_MACOS_SHA=808235933b0d522b1e6cc9c2a1899d040c276bda6a7c1d9d9e5ba2c6b79d1c44
ORT_LINUX_NAME=ort-x86_64-unknown-linux-gnu.tar.lzma2
ORT_LINUX_SHA=e454f710f8a49f53aa5b4ff51e3454ae1835777e431c6c35c5255ce6f205fd68
ORT_MACOS_NAME=ort-aarch64-apple-darwin+coreml.tar.lzma2
ORT_MACOS_SHA=6934874e2e953576d9c1db47ff1af39c62c4f4220dbe6f988e131f72879674c7

if [[ $# -ge 3 ]]; then
  inputs_dir=$3
  if [[ "$inputs_dir" != /* ]]; then
    inputs_dir="$PWD/$inputs_dir"
  fi
else
  inputs_dir="$repo_root/.concat-build-inputs"
fi
if [[ ! -d "$inputs_dir" || -L "$inputs_dir" ]]; then
  echo "缺少 Mac 备料目录（或为软链接）: $inputs_dir，拒绝联网拉取源码" >&2
  exit 1
fi
expected_archives=(
  "concat-repo.tar.gz"
  "ffmpeg-linux64.tar.xz"
  "$SKIA_LINUX_NAME"
  "$SKIA_MACOS_NAME"
  "$ORT_LINUX_NAME"
  "$ORT_MACOS_NAME"
)
for required in "${expected_archives[@]}" SHA256SUMS; do
  if [[ ! -f "$inputs_dir/$required" || -L "$inputs_dir/$required" ]]; then
    echo "备料文件缺失或为软链接: $inputs_dir/$required" >&2
    exit 1
  fi
done
expected_dir_list=$(printf '%s\n' "${expected_archives[@]}" SHA256SUMS | LC_ALL=C sort | tr '\n' ' ')
actual_dir_list=$(ls -A1 "$inputs_dir" | LC_ALL=C sort | tr '\n' ' ')
if [[ "$actual_dir_list" != "$expected_dir_list" ]]; then
  echo "备料目录文件清单异常（多出或缺少文件）: $actual_dir_list" >&2
  exit 1
fi
expected_sum_list=$(printf '%s\n' "${expected_archives[@]}" | LC_ALL=C sort | tr '\n' ' ')
(
  cd "$inputs_dir"
  actual_files=$(awk '{print $2}' SHA256SUMS | LC_ALL=C sort | tr '\n' ' ')
  if [[ "$actual_files" != "$expected_sum_list" ]]; then
    echo "SHA256SUMS 文件清单异常: $actual_files" >&2
    exit 1
  fi
  sha256sum -c SHA256SUMS
  printf '%s  %s\n' \
    "$SKIA_LINUX_SHA" "$SKIA_LINUX_NAME" \
    "$SKIA_MACOS_SHA" "$SKIA_MACOS_NAME" \
    "$ORT_LINUX_SHA" "$ORT_LINUX_NAME" \
    "$ORT_MACOS_SHA" "$ORT_MACOS_NAME" | sha256sum -c -
)
log_ts "校验并解包 Mac 备料"
mkdir -p "$work/repo/.git"
python3 - "$inputs_dir/concat-repo.tar.gz" "$work/repo/.git" <<'PY'
import sys
import tarfile
from pathlib import Path, PurePosixPath

archive_path, dest = Path(sys.argv[1]), Path(sys.argv[2])
with tarfile.open(archive_path, "r:gz") as tar:
    members = tar.getmembers()
    for member in members:
        parts = PurePosixPath(member.name).parts
        if not parts or member.name.startswith("/") or ".." in parts:
            sys.exit(f"unsafe archive entry: {member.name}")
        if not (member.isfile() or member.isdir()):
            sys.exit(f"unsupported archive entry: {member.name}")
    extra = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
    tar.extractall(dest, members=members, **extra)
PY
git -C "$work/repo" config core.bare false
git -C "$work/repo" checkout -f HEAD
cd "$work/repo"
test "$(git rev-parse HEAD)" = "$CONCAT_COMMIT"
test "$(git rev-parse HEAD^)" = ef21b1520bb72fd49f6db26191f80784f0ab491f
digest=$(git diff --no-color --abbrev=7 HEAD^ HEAD -- src | sed 's/^ $//' | sha256sum)
test "$digest" = "${CONCAT_BASE_PATCH:-$CONCAT_PATCH}  -"
if [[ "${profile:-release}" == embed ]]; then
  git apply --check "$embed_patch"
  git apply "$embed_patch"
  log_ts "已应用 concat-embed.patch"
fi

ffmpeg_sha=$(awk '
  /^[[:space:]]*(#|$)/ { next }
  $1 == "ffmpeg-linux64" { print $3; found = 1; exit }
  END { exit !found }
' "$work/repo/scripts/ci/deps.lock")
test -n "$ffmpeg_sha"
printf '%s  %s\n' "$ffmpeg_sha" "$inputs_dir/ffmpeg-linux64.tar.xz" | sha256sum -c -
log_ts "Mac 备料校验通过"

download() {
  local url=$1 out=$2 want=$3 label=${4:-$(basename "$2")}
  local tmp="$out.part" got_bytes rc=0
  local proto_flags=(--proto '=https' --proto-redir '=https')
  if [[ "${CONCAT_ALLOW_HTTP_TEST:-0}" = 1 && "$url" == http://127.0.0.1:* ]]; then
    proto_flags=(--proto '=http' --proto-redir '=http')
  fi
  calc_download_step_timeout "$label" "$url"
  rm -f -- "$tmp"
  log_ts "开始下 ${label}：${url}（时限 ${STEP_TIMEOUT}s）"
  timeout "$STEP_TIMEOUT" curl -qfsSL "${proto_flags[@]}" \
    --connect-timeout 15 --max-time "$STEP_TIMEOUT" \
    "$url" -o "$tmp" || rc=$?
  if (( rc != 0 )); then
    got_bytes=$(file_bytes "$tmp")
    rm -f -- "$tmp"
    log_ts "下载失败（rc=${rc}）：步骤=${label}，地址=${url}，已下=${got_bytes} B" >&2
    return 1
  fi
  got_bytes=$(file_bytes "$tmp")
  if ! printf '%s  %s\n' "$want" "$tmp" | sha256sum -c - >/dev/null 2>&1; then
    rm -f -- "$tmp"
    log_ts "下载校验失败：步骤=${label}，地址=${url}，已下=${got_bytes} B" >&2
    return 1
  fi
  mv -f -- "$tmp" "$out"
  log_ts "下好了 ${label}，$(format_size "$got_bytes")"
}

download_mirrors() {
  local label=$1 out=$2 want=$3
  shift 3
  local total=$# idx=0 url last_url=""
  for url in "$@"; do
    idx=$(( idx + 1 ))
    last_url=$url
    calc_download_step_timeout "$label" "$url"
    log_ts "尝试下 ${label}（镜像 ${idx}/${total}）：${url}"
    if download "$url" "$out" "$want" "$label"; then
      return 0
    fi
    if (( SECONDS - DOWNLOAD_STARTED_AT >= DOWNLOAD_TOTAL_BUDGET )); then
      log_ts "下载总时限已到（${DOWNLOAD_TOTAL_BUDGET}s）：步骤=${label}，地址=${url}，已下=0 B" >&2
      exit 1
    fi
    if (( idx < total )); then
      log_ts "${label} 镜像 ${idx}/${total} 失败，切换下一个镜像" >&2
    fi
  done
  log_ts "下载全部失败：步骤=${label}，最后地址=${last_url}，已下=0 B（共试 ${total} 个镜像）" >&2
  exit 1
}

write_cargo_config() {
  local mode=$1 cfg="$CARGO_HOME/config.toml" tmp="$CARGO_HOME/.config.toml.tmp"
  mkdir -p "$CARGO_HOME"
  if [[ "$mode" == official ]]; then
    rm -f -- "$cfg" "$tmp"
    return 0
  fi
  local url
  if [[ "$mode" == ustc ]]; then
    url="sparse+https://mirrors.ustc.edu.cn/crates.io-index/"
  elif [[ "$mode" == rsproxy ]]; then
    url="sparse+https://rsproxy.cn/index/"
  else
    log_ts "未知 crates 镜像模式: $mode" >&2
    exit 1
  fi
  cat > "$tmp" <<EOF
[source.crates-io]
replace-with = "$mode"

[source.$mode]
registry = "$url"
EOF
  mv -f -- "$tmp" "$cfg"
}

apt_cmd=(env DEBIAN_FRONTEND=noninteractive apt-get)
if [[ $(id -u) -ne 0 ]]; then
  if ! command -v sudo >/dev/null 2>&1; then
    echo "非 root 且未安装 sudo，无法安装编译依赖" >&2
    exit 1
  fi
  if ! sudo -n true >/dev/null 2>&1; then
    echo "非 root 且无免密 sudo 权限，无法安装编译依赖" >&2
    exit 1
  fi
  apt_cmd=(sudo -n env DEBIAN_FRONTEND=noninteractive apt-get)
fi
if [[ -z "${RBOX_MIRROR_APT:-}" && -r "${RBOX_MIRRORS_ENV:-$HOME/.prbox/mirrors.env}" ]]; then
  # shellcheck disable=SC1090
  . "${RBOX_MIRRORS_ENV:-$HOME/.prbox/mirrors.env}"
fi
apt_mirrors=()
if [[ -n "${RBOX_MIRROR_APT:-}" ]]; then
  apt_mirrors+=("${RBOX_MIRROR_APT%/}/")
fi
for m in "https://mirrors.ustc.edu.cn/ubuntu/" "https://mirrors.tuna.tsinghua.edu.cn/ubuntu/"; do
  skip=0
  for seen in "${apt_mirrors[@]+"${apt_mirrors[@]}"}"; do
    [[ "$seen" == "$m" ]] && skip=1
  done
  (( skip == 0 )) && apt_mirrors+=("$m")
done
apt_pkgs=(build-essential cmake clang libclang-dev libssl-dev pkg-config libfontconfig1-dev
  libfreetype6-dev libxkbcommon-dev libgl1-mesa-dev libgtk-3-dev libasound2-dev
  libxkbcommon-x11-0 xz-utils)
apt_done=0
if [[ -n "${work:-}" ]] && { [[ -f /etc/apt/sources.list.d/ubuntu.sources ]] || [[ -f /etc/apt/sources.list ]]; }; then
  declare -F log_ts >/dev/null || log_ts() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*"; }
  for mirror in "${apt_mirrors[@]}"; do
    apt_tmp="$work/apt-mirror"
    rm -rf -- "$apt_tmp"
    mkdir -p "$apt_tmp/parts"
    matched=0
    apt_opts=()
    if [[ -f /etc/apt/sources.list.d/ubuntu.sources ]] && grep -Eq 'https?://(cn\.)?(archive|security)\.ubuntu\.com/ubuntu/?' /etc/apt/sources.list.d/ubuntu.sources; then
      sed -E "s@https?://(cn\\.)?(archive|security)\\.ubuntu\\.com/ubuntu/?@${mirror}@g" /etc/apt/sources.list.d/ubuntu.sources > "$apt_tmp/parts/ubuntu.sources"
      apt_opts=(-o Dir::Etc::sourcelist=/dev/null -o "Dir::Etc::sourceparts=$apt_tmp/parts")
      matched=1
    elif [[ -f /etc/apt/sources.list ]] && grep -Eq 'https?://(cn\.)?(archive|security)\.ubuntu\.com/ubuntu/?' /etc/apt/sources.list; then
      sed -E "s@https?://(cn\\.)?(archive|security)\\.ubuntu\\.com/ubuntu/?@${mirror}@g" /etc/apt/sources.list > "$apt_tmp/sources.list"
      apt_opts=(-o "Dir::Etc::sourcelist=$apt_tmp/sources.list" -o Dir::Etc::sourceparts=-)
      matched=1
    fi
    (( matched == 0 )) && break
    log_ts "安装系统依赖（apt 镜像：${mirror}）"
    if timeout 300 "${apt_cmd[@]}" -qq update "${apt_opts[@]}" &&
       timeout 300 "${apt_cmd[@]}" -qq install -y --no-install-recommends "${apt_opts[@]}" "${apt_pkgs[@]}"; then
      log_ts "系统依赖装好了（apt 镜像：${mirror}）"
      apt_done=1
      break
    fi
    log_ts "apt 镜像 ${mirror} 失败，尝试下一个源" >&2
  done
fi
if (( apt_done == 0 )); then
  "${apt_cmd[@]}" -qq update
  "${apt_cmd[@]}" -qq install -y --no-install-recommends "${apt_pkgs[@]}"
fi
cd "$work"
export CARGO_HOME="$work/cargo" RUSTUP_HOME="$work/rust" PATH="$work/cargo/bin:$PATH"
export CARGO_NET_RETRY=5 CARGO_HTTP_TIMEOUT=120 CARGO_HTTP_LOW_SPEED_LIMIT=1024
export CARGO_REGISTRIES_CRATES_IO_PROTOCOL=sparse

download_mirrors "rustup-init" rustup-init "$RUSTUP_INIT_SHA" \
  "https://mirrors.ustc.edu.cn/rust-static/rustup/archive/1.28.2/x86_64-unknown-linux-gnu/rustup-init" \
  "https://rsproxy.cn/rustup/archive/1.28.2/x86_64-unknown-linux-gnu/rustup-init" \
  "https://static.rust-lang.org/rustup/archive/1.28.2/x86_64-unknown-linux-gnu/rustup-init"
chmod +x rustup-init

toolchain_ok=0
rust_mirrors=(
  "https://mirrors.ustc.edu.cn/rust-static|https://mirrors.ustc.edu.cn/rust-static/rustup"
  "https://rsproxy.cn|https://rsproxy.cn/rustup"
  "https://static.rust-lang.org|https://static.rust-lang.org/rustup"
)
total_rust=${#rust_mirrors[@]}
idx=0
for pair in "${rust_mirrors[@]}"; do
  idx=$(( idx + 1 ))
  dist_server=${pair%%|*}
  update_root=${pair##*|}
  manifest_url="${dist_server}/dist/channel-rust-1.95.0.toml"
  log_ts "尝试工具链 1.95.0（镜像 ${idx}/${total_rust}）：${dist_server}"
  if ! download "$manifest_url" "$work/channel-rust-1.95.0.toml" "$RUST_MANIFEST_SHA" "工具链清单"; then
    if (( SECONDS - DOWNLOAD_STARTED_AT >= DOWNLOAD_TOTAL_BUDGET )); then
      log_ts "下载总时限已到（${DOWNLOAD_TOTAL_BUDGET}s）：步骤=工具链清单，地址=${manifest_url}，已下=0 B" >&2
      exit 1
    fi
    continue
  fi
  calc_download_step_timeout "工具链 1.95.0" "$dist_server"
  log_ts "开始下工具链 1.95.0（镜像 ${idx}/${total_rust}，时限 ${STEP_TIMEOUT}s）：${dist_server}"
  rm -rf -- "$RUSTUP_HOME" "$CARGO_HOME/bin"
  rc=0
  RUSTUP_DIST_SERVER="$dist_server" RUSTUP_UPDATE_ROOT="$update_root" \
    timeout "$STEP_TIMEOUT" ./rustup-init -y --no-modify-path --profile minimal \
    --default-toolchain 1.95.0 --target aarch64-apple-darwin || rc=$?
  if (( rc == 0 )); then
    toolchain_bytes=$(dir_bytes "$RUSTUP_HOME")
    log_ts "下好了工具链 1.95.0，$(format_size "$toolchain_bytes")"
    toolchain_ok=1
    break
  fi
  got_bytes=$(dir_bytes "$RUSTUP_HOME/downloads")
  log_ts "工具链 1.95.0 下载失败（rc=${rc}）：步骤=工具链 1.95.0，地址=${dist_server}，已下=${got_bytes} B" >&2
  rm -rf -- "$RUSTUP_HOME" "$CARGO_HOME/bin"
  if (( SECONDS - DOWNLOAD_STARTED_AT >= DOWNLOAD_TOTAL_BUDGET )); then
    log_ts "下载总时限已到（${DOWNLOAD_TOTAL_BUDGET}s）：步骤=工具链 1.95.0，地址=${dist_server}，已下=${got_bytes} B" >&2
    exit 1
  fi
  if (( idx < total_rust )); then
    log_ts "工具链 1.95.0 镜像 ${idx}/${total_rust} 失败，切换下一个镜像" >&2
  fi
done
if (( toolchain_ok == 0 )); then
  log_ts "工具链 1.95.0 全部镜像失败" >&2
  exit 1
fi
export RUSTUP_TOOLCHAIN=1.95.0

download_mirrors "Zig 0.15.2" zig.tar.xz "$ZIG_SHA" \
  "https://pkg.machengine.org/zig/zig-x86_64-linux-0.15.2.tar.xz" \
  "https://zigmirror.com/zig-x86_64-linux-0.15.2.tar.xz" \
  "https://ziglang.org/download/0.15.2/zig-x86_64-linux-0.15.2.tar.xz"
log_ts "解包 Zig 0.15.2"
tar -xf zig.tar.xz
export PATH="$work/zig-x86_64-linux-0.15.2:$PATH"
CONCAT_RUST=$(rustc --version | cut -d' ' -f2)
CONCAT_ZIG=$(zig version)
export CONCAT_RUST CONCAT_ZIG
test "$CONCAT_RUST/$CONCAT_ZIG" = 1.95.0/0.15.2

if grep -q 'source = "git+' "$work/repo/src/Cargo.lock"; then
  log_ts "Cargo.lock 含 git 依赖，需改为从 Mac 备料送达，停止远端拉取" >&2
  exit 1
fi
crates_ok=0
for mode in ustc rsproxy official; do
  calc_download_step_timeout "crates 依赖" "$mode"
  write_cargo_config "$mode"
  log_ts "开始拉取 crates 依赖（镜像 ${mode}，时限 ${STEP_TIMEOUT}s）"
  if timeout "$STEP_TIMEOUT" cargo fetch --locked --manifest-path "$work/repo/src/Cargo.toml" --target aarch64-apple-darwin; then
    if [[ "$cargo_profile" == release ]]; then
      calc_download_step_timeout "crates 依赖（host）" "$mode"
      if ! timeout "$STEP_TIMEOUT" cargo fetch --locked --manifest-path "$work/repo/src/Cargo.toml"; then
        crates_bytes=$(dir_bytes "$CARGO_HOME/registry/cache")
        log_ts "crates 依赖（host）拉取失败（镜像 ${mode}，已下=${crates_bytes} B），切换下一个源" >&2
        continue
      fi
    fi
    crates_bytes=$(dir_bytes "$CARGO_HOME/registry/cache")
    log_ts "下好了 crates 依赖（镜像 ${mode}），$(format_size "$crates_bytes")"
    crates_ok=1
    break
  fi
  crates_bytes=$(dir_bytes "$CARGO_HOME/registry/cache")
  log_ts "crates 依赖拉取失败（镜像 ${mode}，已下=${crates_bytes} B），切换下一个源" >&2
done
if (( crates_ok == 0 )); then
  log_ts "crates 依赖拉取全部失败" >&2
  exit 1
fi

log_ts "解包 ffmpeg 与预编译依赖（skia / onnxruntime）"
export FFMPEG_DIR="$work/ffmpeg"
mkdir "$FFMPEG_DIR"
tar -xf "$inputs_dir/ffmpeg-linux64.tar.xz" -C "$FFMPEG_DIR" --strip-components=1

extract_ort_lzma2() {
  local archive=$1 dest=$2
  mkdir -p "$dest"
  python3 - "$archive" "$dest" <<'PY'
import io
import lzma
import sys
import tarfile
from pathlib import Path, PurePosixPath

archive_path, dest = Path(sys.argv[1]), Path(sys.argv[2])
raw = lzma.decompress(
    archive_path.read_bytes(),
    format=lzma.FORMAT_RAW,
    filters=[{"id": lzma.FILTER_LZMA2, "dict_size": 1 << 26}],
)
with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
    members = tar.getmembers()
    for member in members:
        parts = PurePosixPath(member.name).parts
        if not parts or member.name.startswith("/") or ".." in parts or not member.isfile():
            sys.exit(f"unsafe ort entry: {member.name}")
    extra = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
    tar.extractall(dest, members=members, **extra)
if not (dest / "libonnxruntime.a").is_file():
    sys.exit("missing libonnxruntime.a after extraction")
PY
}
extract_ort_lzma2 "$inputs_dir/$ORT_LINUX_NAME" "$work/ort-linux"
extract_ort_lzma2 "$inputs_dir/$ORT_MACOS_NAME" "$work/ort-macos"

export SKIA_BINARIES_URL="file://$inputs_dir/skia-binaries-{key}.tar.gz"
DEAD_PROXY_PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); p=s.getsockname()[1]; s.close(); print(p)')
OFFLINE_PROXY="http://127.0.0.1:${DEAD_PROXY_PORT}"

prebuild_offline_dep() {
  local pkg=$1 ver=$2 features=$3 ort_dir=$4 logfile=$5
  shift 5
  local pre_dir="$work/prebuild-${pkg}-$(echo "$features" | tr ',' '-')"
  rm -rf -- "$pre_dir"
  mkdir -p "$pre_dir/src"
  cat > "$pre_dir/Cargo.toml" <<EOF
[package]
name = "concat-prebuild-check"
version = "0.0.0"
edition = "2024"

[dependencies]
$pkg = { version = "=$ver", default-features = false, features = [$(printf '"%s",' ${features//,/ } | sed 's/,$//')] }
EOF
  printf 'pub fn check() {}\n' > "$pre_dir/src/lib.rs"
  cp "$work/repo/src/Cargo.lock" "$pre_dir/Cargo.lock"
  local rc=0
  ORT_LIB_PATH="$ort_dir" \
    http_proxy="$OFFLINE_PROXY" https_proxy="$OFFLINE_PROXY" all_proxy="$OFFLINE_PROXY" \
    HTTP_PROXY="$OFFLINE_PROXY" HTTPS_PROXY="$OFFLINE_PROXY" ALL_PROXY="$OFFLINE_PROXY" \
    no_proxy="" NO_PROXY="" \
    run_cargo_with_heartbeat "预编 ${pkg}" "$logfile" \
    cargo build --offline --manifest-path "$pre_dir/Cargo.toml" --target-dir "$work/repo/src/target" "$@" || rc=$?
  if (( rc != 0 )); then
    local urls
    urls=$(grep -Eo 'https?://[^ "'"'"'<>]+' "$logfile" 2>/dev/null | sort -u | tr '\n' ' ' || true)
    log_ts "预编失败：包=${pkg}（退出码 ${rc}），日志里的地址=${urls:-无}" >&2
    exit 1
  fi
  if [[ "$pkg" == skia-bindings ]]; then
    local out
    for out in $(find "$work/repo/src/target" -path '*/build/skia-bindings-*/output' 2>/dev/null | sort); do
      grep -E 'TRYING TO DOWNLOAD|FROM:|DOWNLOAD AND INSTALL' "$out" || true
    done
  fi
}

export CARGO_BUILD_JOBS=6 CARGO_INCREMENTAL=0
cd repo/src
if [[ "$cargo_profile" == release ]]; then
  CARGO_PROFILE_DEV_DEBUG=0 prebuild_offline_dep skia-bindings 0.157.0 \
    "binary-cache,embed-icudtl,ganesh,pdf,gl,vulkan" "$work/ort-linux" "$work/prebuild-skia-linux.log"
  CARGO_PROFILE_DEV_DEBUG=0 prebuild_offline_dep ort-sys 2.0.0-rc.13 \
    "std,api-27,download-binaries,tls-native,copy-dylibs" "$work/ort-linux" "$work/prebuild-ort-linux.log"
  LD_LIBRARY_PATH="$FFMPEG_DIR/lib" CARGO_PROFILE_TEST_DEBUG=0 \
    ORT_LIB_PATH="$work/ort-linux" \
    http_proxy="$OFFLINE_PROXY" https_proxy="$OFFLINE_PROXY" all_proxy="$OFFLINE_PROXY" \
    HTTP_PROXY="$OFFLINE_PROXY" HTTPS_PROXY="$OFFLINE_PROXY" ALL_PROXY="$OFFLINE_PROXY" \
    no_proxy="" NO_PROXY="" \
    run_cargo_with_heartbeat "release 单测" "$work/ticket.log" \
    cargo test --locked --offline -p concat --lib studio_return_binds_each_export_to_one_ticket
  grep -F 'test result: ok. 1 passed' "$work/ticket.log"
  cargo clean
fi

# Keep the host compiler and linker intact for build scripts and proc macros.
mkdir "$work/cross"
for tool in ar ranlib; do
  printf '#!/bin/sh\nexec zig %s "$@"\n' "$tool" > "$work/cross/$tool"
done
# cc-rs and CMake append Apple's arm64 spelling. Zig accepts aarch64 only.
cat > "$work/cross/cc" <<'WRAPPER'
#!/usr/bin/env bash
set -euo pipefail
args=()
while (( $# )); do
  case $1 in
    -arch|-target|--target|-isysroot) shift 2 ;;
    --target=*|-target=*|-mmacosx-version-min=*|-gfull) shift ;;
    *) args+=("$1"); shift ;;
  esac
done
exec zig "${0##*/}" -target aarch64-macos.12.0 "${args[@]}"
WRAPPER
ln -s cc "$work/cross/c++"
printf '#!/bin/bash\nexec bash %q collect "$@"\n' "$script" > "$work/cross/collect"
chmod +x "$work"/cross/*
export CC_aarch64_apple_darwin="$work/cross/cc" CXX_aarch64_apple_darwin="$work/cross/c++"
export AR_aarch64_apple_darwin="$work/cross/ar" RANLIB_aarch64_apple_darwin="$work/cross/ranlib"
export CARGO_TARGET_AARCH64_APPLE_DARWIN_LINKER="$work/cross/collect"
export MACOSX_DEPLOYMENT_TARGET=12.0 CMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY
export CMAKE_OSX_ARCHITECTURES=arm64 CMAKE_AR="$work/cross/ar" CMAKE_RANLIB="$work/cross/ranlib"
export GGML_ACCELERATE=OFF GGML_METAL=OFF GGML_NATIVE=OFF GGML_OPENMP=OFF
# ggml defaults to Apple BLAS. CMake requires install_name_tool even for static archives.
export GGML_BLAS=OFF
printenv GGML_BLAS | grep -qFx OFF
export CMAKE_INSTALL_NAME_TOOL=/bin/true
printenv CMAKE_INSTALL_NAME_TOOL | grep -qFx /bin/true
export WHISPER_DONT_GENERATE_BINDINGS=1
# Zig lacks os/log.h. Use Bungee's stderr branch in the disposable checkout.
bungee=crates/concat-stretch/third_party/bungee/src/Instrumentation.cpp
python3 - "$script" "$bungee" <<'PY'
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(sys.argv[1]).parents[2]))
from atomic_write import atomic_write_text

for source, pattern, replacement in (
    ("crates/concat-speech/Cargo.toml", r'^whisper-rs = .*features = \["metal"\].*$', ""),
    ("patches/whisper-rs-sys/build.rs", r"^.*rustc-link-lib=framework=Accelerate.*$", ""),
    # concat-speech probes ggml-metal on macOS even when whisper-rs has Metal disabled.
    ("crates/concat-speech/src/transcribe.rs",
     r"^fn whisper_gpu\(\) -> Result<String, String> \{\n(?:[ \t].*\n|\n)+^}",
     'fn whisper_gpu() -> Result<String, String> {\n    Err("this build has no GPU path".to_owned())\n}'),
    (sys.argv[2], re.escape("defined(__APPLE__)"), "defined(BUNGEE_OS_LOG)"),
):
    path = Path(source)
    original = path.read_text()
    updated, count = re.subn(pattern, replacement, original, flags=re.MULTILINE)
    if not count or updated == original:
        sys.exit(f"cross-build patch did not match: {path}")
    atomic_write_text(path, updated)
    if path.read_text() != updated or "ggml_backend_metal_supports_family" in updated:
        sys.exit(f"cross-build patch verification failed: {path}")
PY
grep -qF 'defined(BUNGEE_OS_LOG)' "$bungee"
# The public avconfig values coincide for little-endian x86_64 and arm64.
config="$FFMPEG_DIR/include/libavutil/avconfig.h"
grep -Eq '^#define AV_HAVE_BIGENDIAN +0$' "$config"
grep -Eq '^#define AV_HAVE_FAST_UNALIGNED +1$' "$config"
ziglib="$work/zig-x86_64-linux-0.15.2/lib"
export BINDGEN_EXTRA_CLANG_ARGS_aarch64_apple_darwin="--target=arm64-apple-macos12 -nostdinc -isystem $ziglib/include -isystem $ziglib/libc/include/any-macos-any"
export CARGO_PROFILE_RELEASE_DEBUG=0 CARGO_PROFILE_RELEASE_STRIP=none
export CARGO_PROFILE_QUICK_DEBUG=0 CARGO_PROFILE_QUICK_STRIP=none CARGO_PROFILE_QUICK_BUILD_OVERRIDE_OPT_LEVEL=0
prebuild_offline_dep skia-bindings 0.157.0 \
  "binary-cache,embed-icudtl,ganesh,pdf,gl,metal" "$work/ort-macos" "$work/prebuild-skia-macos.log" \
  --profile "$cargo_profile" --target aarch64-apple-darwin
prebuild_offline_dep ort-sys 2.0.0-rc.13 \
  "std,api-27,download-binaries,tls-native,copy-dylibs,coreml" "$work/ort-macos" "$work/prebuild-ort-macos.log" \
  --profile "$cargo_profile" --target aarch64-apple-darwin
ORT_LIB_PATH="$work/ort-macos" \
  http_proxy="$OFFLINE_PROXY" https_proxy="$OFFLINE_PROXY" all_proxy="$OFFLINE_PROXY" \
  HTTP_PROXY="$OFFLINE_PROXY" HTTPS_PROXY="$OFFLINE_PROXY" ALL_PROXY="$OFFLINE_PROXY" \
  no_proxy="" NO_PROXY="" \
  run_cargo_with_heartbeat "编 concat ${profile} (aarch64-apple-darwin)" "$work/build.log" \
  cargo build --locked --offline --profile "$cargo_profile" --target aarch64-apple-darwin -p concat --bin concat
test -s "$CONCAT_PACKAGE"
mkdir -p "$dest"
mv "$CONCAT_PACKAGE" "$dest/link.tar.gz"
cd "$dest"
sha256sum link.tar.gz
end_free_gb=$(disk_free_gb "$work")
[[ -n "$end_free_gb" ]] && record_min_disk_gb "$end_free_gb"
min_disk_gb=""
if [[ -n "${DISK_MIN_FILE:-}" && -r "$DISK_MIN_FILE" ]]; then
  min_disk_gb=$(cat "$DISK_MIN_FILE" 2>/dev/null || true)
fi
if [[ "$min_disk_gb" =~ ^[0-9]+$ ]]; then
  min_disk_note="编译过程中磁盘最少剩 ${min_disk_gb} GB"
else
  min_disk_note="编译过程中磁盘最少剩 没量到"
fi
log_ts "编好了，link.tar.gz $(format_size "$(stat -c %s link.tar.gz)")（总耗时 ${SECONDS}s，${min_disk_note}）"
