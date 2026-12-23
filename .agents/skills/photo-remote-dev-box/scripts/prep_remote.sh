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
  # A bare temp machine may have neither uv nor pip nor curl, only python3.
  export PATH="$HOME/.local/bin:$PATH"
  if ! command -v uv >/dev/null; then
    echo '[photo] 这台机器没有 uv，先装到用户目录' >&2
    timeout 300 python3 - "$UV_INDEX_URL" "$HOME/.local/bin/uv" >&2 <<'PY' || { echo '没有 uv，也没装上；换一台机器重试' >&2; exit 127; }
import hashlib, io, os, re, sys, zipfile
from urllib.parse import urljoin
from urllib.request import Request, urlopen
def fetch(url):  # the mirror refuses Python's default client name
    return urlopen(Request(url, headers={'User-Agent': 'wheel-fetch/1.0'}), timeout=120).read()
index, target = sys.argv[1].rstrip('/') + '/uv/', sys.argv[2]
wheel = 'uv-0.9.5-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl'
page = fetch(index).decode()
link = next(href for href in re.findall(r'href="([^"]+)"', page) if wheel in href)
data = fetch(urljoin(index, link))
if hashlib.sha256(data).hexdigest() != '6507bbbcd788553ec4ad5a96fa19364dc0f58b023e31d79868773559a83ec181':
    sys.exit('uv 安装包校验不符')
os.makedirs(os.path.dirname(target), exist_ok=True)
with zipfile.ZipFile(io.BytesIO(data)) as archive, open(target + '.new', 'wb') as out:
    out.write(archive.read('uv-0.9.5.data/scripts/uv'))
os.chmod(target + '.new', 0o755)
os.replace(target + '.new', target)
PY
  fi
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
