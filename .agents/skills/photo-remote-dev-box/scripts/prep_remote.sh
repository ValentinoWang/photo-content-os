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
python_range='>=3.12,<3.14'
key="${digest%% *}:$full:$python_range"
python_ok=0
if [[ -x .venv/bin/python ]] && .venv/bin/python -c 'import sys; sys.exit(sys.version_info[:2] not in ((3, 12), (3, 13)))'; then
  python_ok=1
fi
if [[ $full == 0 ]]; then
  echo '[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1' >&2
fi
if [[ $python_ok == 1 && -f $stamp && $(<"$stamp") == "$key" ]]; then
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
  if [[ $python_ok == 0 ]]; then
    timeout -k 5 180 uv venv --clear --python "$python_range" .venv >&2 || {
      rc=$?
      echo "[photo] 创建 Python $python_range 环境失败（退出码 $rc），退回 python3。若版本不符，策划台安装包 mediapilot 0.9.0 会装不上。" >&2
      timeout -k 5 180 uv venv --clear --python python3 .venv >&2
    }
  fi
  timeout 900 uv pip install --python .venv/bin/python -r "$req" >&2 || {
    rc=$?
    echo "Python 依赖下载或安装失败，退出码 $rc" >&2
    exit "$rc"
  }
  printf '%s\n' "$key" > "$stamp"
fi
# Font setup is optional for non-rendering jobs. Leave stdout to ffmpeg.
apt=(apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=10 -o DPkg::Lock::Timeout=30)
if (( EUID != 0 )); then apt=(sudo -n "${apt[@]}"); fi
install_render_package() {
  local package=$1
  if ! apt-cache show "$package" >/dev/null 2>&1; then
    timeout -k 3 45 "${apt[@]}" update -qq >&2 || echo "[photo] ${package} 软件源更新失败 (rc=$?)" >&2
  fi
  timeout -k 3 150 "${apt[@]}" install -y --no-install-recommends "$package" >&2 ||
    echo "[photo] ${package} 安装失败 (rc=$?)，请检查免密 sudo 和软件源" >&2
}
font=/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc
if [[ ! -f $font ]]; then
  install_render_package fonts-noto-cjk
  if [[ ! -f $font ]]; then echo "[photo] 仍缺少中文字体 $font" >&2; fi
fi
# The fixed host gets MLT in setup_remote.sh. Native editor jobs on a lease need it too.
if [[ -d .p1a-wheel || ${PWD##*/} == .suite-* ]] && ! command -v melt >/dev/null; then
  install_render_package melt
fi

# Keep stdout reserved for the ffmpeg handshake. Only a complete, smoke-tested
# install is visible to jobs, even when two worktrees prepare the same host.
prepare_browser() (
  set -euo pipefail
  cache="$HOME/.local/share/photo-rbox"
  mkdir -p "$cache"
  exec 7<"$cache"
  flock -w 80 7
  mirrors=${RBOX_MIRRORS_ENV:-${bin%/*}/mirrors.env}
  if [[ -r $mirrors ]]; then
    # shellcheck source=/dev/null
    source "$mirrors"
  fi
  # The scheduler ships a flat manifest. Browser prep precedes run.sh unpacking it.
  if [[ ${PWD##*/} == .suite-* && -f source.tar.gz ]]; then
    tar -xzf source.tar.gz scripts/atomic_write.py third_party/edit-tools.lock.json \
      third_party/browser-runtime/package{,-lock}.json
  fi
  lock=third_party/edit-tools.lock.json
  read -r nv archive sha256 pw revision version < <(python3 - "$lock" <<'PY'
import json, sys
from pathlib import Path
lock = json.loads(Path(sys.argv[1]).read_text())
node, browser = lock["node"], lock["browser"]
artifact = node["artifacts"]["linux-x64"]
print(node["version"], artifact["file"], artifact["sha256"],
      browser["package_version"], browser["revision"], browser["version"])
PY
  )
  digest=$(sha256sum "$lock" third_party/browser-runtime/package-lock.json | sha256sum)
  target="$cache/runtime-${digest%% *}"
  shell="browsers/chromium_headless_shell-$revision/chrome-headless-shell-linux64/chrome-headless-shell"
  if [[ -x $target/node/bin/node && -x $target/shell && -f $target/browser-runtime/node_modules/playwright/index.mjs &&
        -f $target/browser-runtime/node_modules/playwright/index.js ]]; then
    ln -sfnT "$target" "$cache/browser"
    echo "浏览器 HIT $revision"
    exit 0
  fi

  staging=$(mktemp -d "$cache/.install.XXXXXX")
  trap 'rm -rf -- "$staging"' EXIT
  timeout -k 3 30 python3 - "${RBOX_MIRROR_NODE:-https://cdn.npmmirror.com/binaries/node}/v$nv/$archive" "$staging/node.tgz" "$sha256" <<'PY'
import hashlib, sys
from pathlib import Path
from urllib.request import Request, urlopen
from scripts.atomic_write import atomic_write_stream

url, dest, expected = sys.argv[1:]
digest = hashlib.sha256()
with urlopen(Request(url, headers={"User-Agent": "node-fetch/1.0"}), timeout=15) as response, \
        atomic_write_stream(Path(dest), binary=True) as output:
    while chunk := response.read(1024 * 1024):
        digest.update(chunk)
        output.write(chunk)
    if digest.hexdigest() != expected:
        sys.exit("Node SHA256 校验不符")
PY
  mkdir "$staging/node"
  tar -xzf "$staging/node.tgz" --strip-components=1 -C "$staging/node"
  rm "$staging/node.tgz"
  mkdir "$staging/browser-runtime"
  cp third_party/browser-runtime/package{,-lock}.json "$staging/browser-runtime/"
  cd "$staging"
  export PATH="$staging/node/bin:$PATH" PLAYWRIGHT_BROWSERS_PATH="$staging/browsers"
  [[ $(node -v) == "v$nv" ]] || { echo 'Node 版本不符'; exit 1; }
  export npm_config_registry="${RBOX_MIRROR_NPM:-https://registry.npmmirror.com}"
  timeout -k 3 25 npm ci --prefix browser-runtime --ignore-scripts --no-audit --no-fund --fetch-retries=1
  cli=browser-runtime/node_modules/.bin/playwright
  [[ $("$cli" --version) == "Version $pw" ]] || { echo 'Playwright 版本不符'; exit 1; }
  PLAYWRIGHT_DOWNLOAD_HOST="${RBOX_MIRROR_PLAYWRIGHT:-https://cdn.npmmirror.com/binaries/playwright}" \
    timeout -k 3 45 "$cli" install chromium --only-shell || timeout -k 3 45 "$cli" install chromium --only-shell
  [[ -x $shell ]] || { echo "未找到 Chromium 修订 $revision"; exit 1; }
  libs=$(ldd "$shell")
  if [[ $libs == *"not found"* ]]; then
    timeout -k 3 30 "${apt[@]}" update -qq
    sound=libasound2
    if apt-cache show libasound2t64 >/dev/null 2>&1; then sound=libasound2t64; fi
    timeout -k 3 50 "${apt[@]}" install -y --no-install-recommends "$sound" libnss3 libnspr4 libatk1.0-0 \
      libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
      libgbm1 libpango-1.0-0 libcairo2 libatspi2.0-0 libxshmfence1 libglib2.0-0
  fi
  timeout -k 3 10 node - "$version" <<'JS'
const {chromium} = require('./browser-runtime/node_modules/playwright');
chromium.launch().then(async browser => {
  const actual = browser.version();
  await browser.close();
  if (actual !== process.argv[2]) throw Error('Chromium 版本不符 ' + actual);
}).catch(error => { console.error(error.message); process.exit(1); });
JS
  ln -s "$shell" shell
  if [[ -d $target ]]; then rm -rf -- "$target"; fi
  mv -T "$staging" "$target"
  ln -sfnT "$target" "$cache/browser"
  echo "Node $nv Playwright $pw Chromium $revision"
)

started=$SECONDS
set +e
browser_log=$(prepare_browser 2>&1)
browser_rc=$?
set -e
if (( browser_rc == 0 )); then
  echo "[photo] ${browser_log##*$'\n'} ($((SECONDS - started))s)" >&2
else
  if [[ -L $HOME/.local/share/photo-rbox/browser ]]; then unlink "$HOME/.local/share/photo-rbox/browser"; fi
  reason=$(printf '%s\n' "$browser_log" | grep -Ei 'error|失败|not found|不符|未找到|sudo:|^E:' | head -n 1 || true)
  reason=${reason:-${browser_log##*$'\n'}}
  if (( browser_rc == 124 )); then reason="准备超时 $reason"; fi
  echo "[photo] 浏览器不可用，跳过相关测试 (rc=$browser_rc) ${reason:0:220}" >&2
fi
cd "$bin"
if [[ -x ffmpeg && -f $sha.sum ]] && sha256sum --status -c "$sha.sum"; then
  echo hit
else
  echo upload
fi
