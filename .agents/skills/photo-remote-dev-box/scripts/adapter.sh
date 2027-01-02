# shellcheck shell=bash
# Project settings and setup hooks for Core rbox.
RBOX_PROJECT_ROOT=/Users/vsiyo/Desktop/创业项目/内容创作/production-desk
# shellcheck disable=SC2034 # Core rbox reads HOST after sourcing this adapter.
HOST="${RBOX_HOST:-auto}"
# 上传和清理不能各选一台机器。
# shellcheck disable=SC2034 # Core dispatches to rbox_media_*.
RBOX_COMMANDS=(media-push media-clean)
case ${1:-} in
  media-push|media-clean)
    if [ "$HOST" = auto ]; then RBOX_HOST=he-dev; fi ;;
esac
RBOX_PROJECT_SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
RBOX_REMOTE_ROOT=/root/pco
RBOX_LOGDIR=/root/.prbox
RBOX_DEPLOY_LOG="${RBOX_DEPLOY_LOG:-$HOME/.local/share/photo-rbox/devbox-deploy-times.tsv}"
# shellcheck disable=SC2034 # Core rbox passes this array to filter_list.py.
RBOX_EXCLUDES=('.git' node_modules '.venv*' .tools __pycache__ .pytest_cache private
  '.claude*' '.codex*' '.env*' '*.local.json' '*.local.env' '*.local.txt' '*.pyc'
  .DS_Store auth.json .credentials.json '*.pem' '*.key' evidence agents-results)
WT_ROOTS=(/private/tmp/task-worktrees /Users/vsiyo/.local/share/task-worktrees)
RBOX_WT=/root/pco-wt
TOOLS="${RBOX_LOCAL_ROOT:-$RBOX_PROJECT_ROOT}/.tools"; CJK=/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc
RBOX_REMOTE_ENV="export PHOTO_BIN=$RBOX_LOGDIR/bin PATH=$RBOX_LOGDIR/bin:$TOOLS/node/bin:/root/.local/bin:\$PATH CI=true LOCAL_MEDIA_ROOT=$(printf %q "$HOME/Desktop/照片筛选") PHOTO_CONTENT_OS_DEVBOX=1 \
HARNESS_CORE=$(printf %q "$HARNESS_ROOT/Core") UI_COPY_QUALITY_CHECKER=$(printf %q "$HARNESS_ROOT/Core/skills/ui-copy-quality/scripts/check_ui_copy_quality.py") \
DIRECT_VIDEO_FONT=$CJK VIDEO_RENDER_TEST_FONT=$CJK; mkdir -p $RBOX_LOGDIR/tmp /root/media-root; photo_tools=$(printf %q "$TOOLS")"
# Core evaluates this on the remote host, both before prep and for the actual job.
RBOX_REMOTE_ENV+='
if [ -f "$PWD/.p1a-wheel/video-schemas.json" ]; then export PF_MC_OPENAPI="$PWD/.p1a-wheel/video-schemas.json"; fi
unset VIDEO_RENDER_PLAYWRIGHT_MODULE PLAYWRIGHT_MODULE VIDEO_RENDER_BROWSER VIDEO_RENDER_TEST_BROWSER
if [ "${RBOX_IMAGE_LEASE:-0}" = 1 ]; then
  photo_tools="$HOME/.local/share/photo-rbox/browser"
  photo_shell="$photo_tools/shell"
else
  photo_shell="$photo_tools/browsers/chromium_headless_shell-1228/chrome-headless-shell-linux64/chrome-headless-shell"
fi
photo_pw="$photo_tools/browser-runtime/node_modules/playwright"
if [ -x "$photo_tools/node/bin/node" ] && [ -f "$photo_pw/index.js" ] && [ -f "$photo_pw/index.mjs" ] && [ -f "$photo_shell" ] && [ -x "$photo_shell" ]; then
  if [ "${RBOX_IMAGE_LEASE:-0}" = 1 ]; then export PATH="$photo_tools/node/bin:$PATH"; fi
  export VIDEO_RENDER_PLAYWRIGHT_MODULE="$photo_pw/index.js" PLAYWRIGHT_MODULE="$photo_pw/index.mjs"
  export VIDEO_RENDER_BROWSER="$photo_shell" VIDEO_RENDER_TEST_BROWSER="$photo_shell"
fi
unset photo_tools photo_pw photo_shell'
task_tmp_dir() { if [ "$(printf %s "$1" | wc -c)" -le 40 ]; then echo "$LOGDIR/tmp/$1"; else echo "$LOGDIR/tmp/$(printf %s "$1" | LC_ALL=C cut -c1-24)-$(printf %s "$1" | cksum | cut -d' ' -f1)"; fi; }
task_tmp() { local t; t="$(task_tmp_dir "$1")"; if [ "${RBOX_KEEP_TMP:-}" = 1 ]; then echo "export TMPDIR=$t; mkdir -p $t"; else echo "export TMPDIR=$t; rm -rf $t; mkdir -p $t; trap 'rm -rf $t' EXIT"; fi; }

rbox_validate_path() {
  local root
  for root in "$LOCAL_ROOT" "${WT_ROOTS[@]}" "$HOME/.photo-content-os/evidence"; do
    [[ "$1" == "$root" || "$1" == "$root/"* ]] && return 0
  done
  return 1
}

# Core 的 list 把 abs 放在命令替换中，路径被拒后仍可能列出当前目录。
if [ "${1:-}" = list ]; then
  LOCAL_ROOT=${RBOX_LOCAL_ROOT:-$RBOX_PROJECT_ROOT}
  photo_list_root=$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "${2:-$LOCAL_ROOT}") || exit $?
  rbox_validate_path "$photo_list_root" || { echo '清单路径不在本项目允许范围' >&2; exit 2; }
fi

photo_media_task() {
  local LC_ALL=C
  [[ ${1:-} =~ ^[A-Za-z0-9-]+$ ]] || { echo '任务名只能含英文字母、数字和连字符' >&2; return 2; }
}

# 两端使用同一计数方法。拒绝同名输入、软链接和凭据，避免覆盖或误传。
photo_media_count() {
  "$@" <<'PY'
import stat, sys
from pathlib import Path

def measure(path):
    info = path.lstat()
    if (path.name.startswith(".") or path.name.lower() in {"auth.json", "id_rsa", "id_ed25519", "secrets"}
            or path.name.lower().endswith((".key", ".pem", ".token", ".local.json", ".local.env", ".local.txt"))):
        sys.exit("素材包含隐藏文件或私密配置，已停止")
    if stat.S_ISREG(info.st_mode):
        yield info.st_size
    elif stat.S_ISDIR(info.st_mode):
        for item in path.iterdir():
            if item.name != ".DS_Store":
                yield from measure(item)
    else:
        sys.exit("素材不能包含软链接或特殊文件")

sources = list(map(Path, sys.argv[1:]))
if len({p.name for p in sources}) != len(sources):
    sys.exit("素材顶层名称重复，请分开任务")
count = size = 0
for source in sources:
    for n in measure(source):
        count += 1
        size += n
if not count:
    sys.exit("没有可上传的文件")
print(count, size)
PY
}

rbox_media_push() {
  local task=${1:-} src expected actual dest
  local -a sources=()
  photo_media_task "$task" || return $?
  shift
  [ "$#" -gt 0 ] || { echo '用法：media-push <任务名> <本机文件或目录…>' >&2; return 2; }
  for src in "$@"; do
    while [[ $src == */ ]]; do src=${src%/}; done
    case ${src##*/} in ''|.|..) echo '请指定有名称的文件或目录' >&2; return 2 ;; esac
    [[ $src == /* ]] || src="$PWD/$src"
    sources+=("$src")
  done
  expected=$(photo_media_count python3 - "${sources[@]}") || return $?
  rbox_select_local_rsync || return $?
  dest="/root/media-root/tasks/$task"
  printf '%s %s 待传 %s 件，%s 字节\n' "$HOST" "$task" "${expected% *}" "${expected#* }"
  rs "umask 077; test \"\$(realpath -m -- '$dest')\" = '$dest' && mkdir -p -- '$dest'" || return $?
  "$RBOX_LOCAL_RSYNC" -rtc --partial --exclude='.*' --exclude='auth.json' --exclude='*.key' --exclude='*.pem' \
    -e "ssh ${SSH_OPTS[*]}" -- \
    "${sources[@]}" "$HOST:$dest/" || return $?
  actual=$(photo_media_count rs "python3 - '$dest'") || return $?
  [ "$expected" = "$actual" ] || { echo "核对失败（件数 字节）：本机 ${expected}，开发机 ${actual}" >&2; return 1; }
  printf '%s:%s/ 核对通过 %s 件，%s 字节\n' "$HOST" "$dest" "${actual% *}" "${actual#* }"
}

rbox_media_clean() {
  local dest
  [ "$#" -eq 1 ] || { echo '用法：media-clean <任务名>' >&2; return 2; }
  photo_media_task "$1" || return $?
  dest="/root/media-root/tasks/$1"
  rs "test \"\$(realpath -m -- '$dest')\" = '$dest' && rm -rf -- '$dest' && test ! -e '$dest'" || return $?
  printf '%s:%s/ 已确认不存在\n' "$HOST" "$dest"
}

rbox_init() {
  local links r
  rs "mkdir -p $(q "$(dirname "$LOCAL_ROOT")") $RBOX_REMOTE_ROOT $RBOX_WT $LOGDIR/tmp $LOGDIR/bin $(q "$HOME/Desktop") &&
      chmod 700 $LOGDIR && { [ -e $(q "$LOCAL_ROOT") ] || [ -L $(q "$LOCAL_ROOT") ] || ln -s $RBOX_REMOTE_ROOT $(q "$LOCAL_ROOT"); }"
    links=""; for r in "${WT_ROOTS[@]}"; do links+="mkdir -p $(q "$(dirname "$r")") && { [ -e $(q "$r") ] || [ -L $(q "$r") ] || ln -s $RBOX_WT $(q "$r"); } && "; done
    # 门禁、渲染默认把截图和帧写到 ~/.photo-content-os/evidence（开发机上是 /root 下）；本机同名路径软链过去，rbox pull 用本机路径就能拉回来
    links+="mkdir -p /root/media-root && { [ -e $(q "$HOME/Desktop/照片筛选") ] || [ -L $(q "$HOME/Desktop/照片筛选") ] || ln -s /root/media-root $(q "$HOME/Desktop/照片筛选"); } && "
    links+="mkdir -p /root/.photo-content-os/evidence && { [ -e $(q "$HOME/.photo-content-os") ] || [ -L $(q "$HOME/.photo-content-os") ] || ln -s /root/.photo-content-os $(q "$HOME/.photo-content-os"); } && "
  rs "$links true"
}

rbox_setup() {
  local pyv
  rbox_init
  push "$LOCAL_ROOT"
  pyv=$("$LOCAL_ROOT/.venv/bin/python" -c 'import platform; print(platform.python_version())')
  "$LOCAL_ROOT/.venv/bin/python" -m pip freeze --exclude-editable | rs "cat > $LOGDIR/freeze.txt"
  # setup_remote.sh can download ffmpeg directly when no verified upload is available.
  rs "touch $LOGDIR/ffmpeg-upload.none && RBOX_MIRRORS_ENV=$(q "$RBOX_MIRRORS_ENV") bash -s -- $(q "$LOCAL_ROOT") $(q "$pyv") $(q "$LOGDIR")" < "$RBOX_PROJECT_SCRIPTS/setup_remote.sh"
}

source "$CORE_SCRIPTS/elastic_adapter.sh"
rbox_enable_elastic_spill "photo-content-os"

# The pool has no lease_workspace.dependencies. Use Core's post-sync hook
# (runs in a subshell, including the full-push fallback).
rbox_after_sync() {
  [ "${WORKSPACE_LEASE:-0}" = 1 ] || return 0
  local cache=${PHOTO_FFMPEG_CACHE:-$HOME/.local/share/photo-rbox/ffmpeg-n9.1-linux64.xz}
  local sha=68ea9917df465ca979ab4a694f913ed0cf03cb405debb206cebfbb871b0ea295
  local full=${PHOTO_FULL_DEPS:-0} actual ready base
  case "$full" in 0|1) ;; *) echo 'PHOTO_FULL_DEPS 仅支持 0 或 1' >&2; exit 2 ;; esac
  base=$(git -C "$4" rev-parse --show-toplevel) || exit $?
  if [ ! -f "$cache" ]; then
    echo "ffmpeg 缓存缺失，请将指定的 9.1 Linux64 单文件 xz 备份恢复到 ${cache}，SHA256 $sha" >&2
    exit 2
  fi
  actual=$(shasum -a 256 < "$cache") || exit $?
  if [ "${actual%% *}" != "$sha" ]; then
    echo "ffmpeg 缓存校验不符，请用 SHA256 为 $sha 的 9.1 单文件 xz 备份替换 $cache" >&2
    exit 3
  fi
  local prep
  prep="set -e; $REMOTE_ENV; bash -s -- deps $(q "$base") \"\$PHOTO_BIN\" $sha $full"
  ready=$(rs "$prep" < "$RBOX_PROJECT_SCRIPTS/prep_remote.sh") || exit $?
  if [ "$ready" = upload ]; then
    rs "set -e; $REMOTE_ENV; tmp=\$(mktemp -d \"\$PHOTO_BIN/.upload.XXXXXX\"); trap 'rm -rf -- \"\$tmp\"' EXIT
      cd \"\$tmp\"; cat > ffmpeg.xz
      echo '$sha  ffmpeg.xz' | sha256sum -c -
      xz -d ffmpeg.xz; chmod 755 ffmpeg
      ./ffmpeg -version | grep -E '^ffmpeg version n?9[.]1'
      sha256sum ffmpeg > checksum
      mv ffmpeg checksum \"\$PHOTO_BIN/\"; cd \"\$PHOTO_BIN\"; mv checksum $sha.sum
      sha256sum --status -c $sha.sum; test \"\$(command -v ffmpeg)\" = \"\$PHOTO_BIN/ffmpeg\"" < "$cache" || {
      rc=$?; echo "ffmpeg 9.1 没有装到位，退出码 $rc" >&2; exit "$rc"; }
  elif [ "$ready" != hit ]; then
    echo "ffmpeg 准备状态异常 $ready" >&2
    exit 2
  else
    echo '[photo] ffmpeg 9.1 HIT' >&2
  fi
  # Only ship public video schemas from the committed planning-desk contract.
  if [[ -d "$base/.p1a-wheel" || ${base##*/} == .suite-* ]]; then
    local planning="${RBOX_PROJECT_ROOT%/*}/planning-desk"
    local spec=apps/media/api/openclaw_app/contracts/media_web_business_pages.openapi.yaml
    git -C "$planning" show "HEAD:$spec" | "$RBOX_PROJECT_ROOT/.venv/bin/python" -I -c '
import json, sys, yaml
schemas = yaml.safe_load(sys.stdin)["components"]["schemas"]
video = {k: v for k, v in schemas.items() if k.startswith("CreationVideo") or k == "PublicId"}
if not {"CreationVideoCandidate", "CreationVideoShotProgress", "PublicId"} <= video.keys():
    sys.exit("策划台视频契约缺少必要定义")
json.dump({"components": {"schemas": video}}, sys.stdout)
' | rs "set -e; cd $(q "$base"); .venv/bin/python -c '
import json, sys
from pathlib import Path
from scripts.atomic_write import write_json_atomic
write_json_atomic(Path(sys.argv[1]), json.load(sys.stdin), random_temp=True)
' .p1a-wheel/video-schemas.json" || { echo '策划台视频契约准备失败，请检查 planning-desk 主目录和本机依赖' >&2; exit 96; }
  fi
  # Core sync ships only the skill directory; the scaling tests also import this helper.
  local perf="$HARNESS_ROOT/Core/scripts/quality/perf_budget.py"
  [ ! -f "$perf" ] || rs "mkdir -p $(q "${perf%/*}") && cat > $(q "$perf")" < "$perf" || {
    rc=$?; echo "性能测试底座没有传到位，退出码 $rc" >&2; exit "$rc"; }
}
