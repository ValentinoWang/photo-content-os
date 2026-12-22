#!/usr/bin/env bash
set -euo pipefail
[[ $1 == deps ]]
cd "$2"
bin=$3
sha=$4
full=$5
mkdir -p "$bin"
exec 9>.venv-photo.lock
flock -w 600 9
stamp=.venv/.photo-dependencies
digest=$(sha256sum requirements-dev.txt)
key="${digest%% *}:$full"
if [[ $full == 0 ]]; then
  echo '[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1' >&2
fi
if [[ -x .venv/bin/python && -f $stamp && $(<"$stamp") == "$key" ]]; then
  echo '[photo] .venv HIT' >&2
else
  req=$(mktemp)
  trap 'rm -f "$req"' EXIT
  if [[ $full == 1 ]]; then
    cp requirements-dev.txt "$req"
  else
    grep -Ev '^(torch|torchvision|open_clip_torch|musicdl)==' requirements-dev.txt > "$req"
  fi
  export UV_INDEX_URL="${RBOX_MIRROR_PIP:-${UV_INDEX_URL:-https://repo.huaweicloud.com/repository/pypi/simple}}"
  rm -f "$stamp"
  if [[ ! -x .venv/bin/python ]]; then
    timeout 180 uv venv --python python3 .venv >&2
  fi
  timeout 900 uv pip install --python .venv/bin/python -r "$req" >&2 || {
    rc=$?
    echo "Python 依赖下载或安装失败，退出码 $rc" >&2
    exit "$rc"
  }
  printf '%s\n' "$key" > "$stamp"
fi
cd "$bin"
if [[ -x ffmpeg && -f $sha.sum ]] && sha256sum --status -c "$sha.sum"; then
  echo hit
else
  echo upload
fi
