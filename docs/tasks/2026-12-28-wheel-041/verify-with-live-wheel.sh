#!/usr/bin/env bash
# 在开发机上下载线上正在发的电脑端安装包，装进私有环境副本，再跑带包的测试；不动共用 .venv。
# 用法：rbox run <工作区> -- bash docs/tasks/2026-12-28-wheel-041/verify-with-live-wheel.sh <测试文件…>
set -euo pipefail
name=mediapilot-0.4.1-py3-none-any.whl
export P1A_AGENT_WHEEL_SHA256=043a252d901f96758406376903e38459d9cd5cd760c0686c926f757faf372244
priv=$(mktemp -d /tmp/pw.XXXXXX)
export P1A_AGENT_WHEEL="$priv/$name"
trap 'rm -rf "$priv"' EXIT
curl -fsS --connect-timeout 15 --max-time 120 --retry 2 -o "$P1A_AGENT_WHEEL" "https://mediapilot.cloud/media/agent/$name"
echo "$P1A_AGENT_WHEEL_SHA256  $P1A_AGENT_WHEEL" | sha256sum -c -
shared=$(readlink -f .venv)
keep=$(mktemp -u "$PWD/.venv-shared.XXXXXX")
restore() { rm -rf .venv; mv "$keep" .venv; rm -rf "$priv"; }
cp -a --reflink=auto "$shared" "$priv/venv"
mv .venv "$keep"
trap restore EXIT
ln -s "$priv/venv" .venv
export PATH="$PWD/.venv/bin:$HOME/.local/bin:$PATH"
export UV_INDEX_URL="${RBOX_MIRROR_PIP:-https://repo.huaweicloud.com/repository/pypi/simple}"
if command -v uv >/dev/null; then
  timeout 300 uv pip install --python .venv/bin/python --reinstall-package mediapilot "$P1A_AGENT_WHEEL"
else
  PIP_INDEX_URL="$UV_INDEX_URL" timeout 300 .venv/bin/python -m pip install --disable-pip-version-check --force-reinstall "$P1A_AGENT_WHEEL"
fi
.venv/bin/python -m pytest -q "$@"
