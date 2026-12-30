开发机 rbox-11c77fe98bcc42448072804fb01c4cbe，退出码 0。
MediaPilot 0.7.0 SHA-256 efd226ad0f182cf770d6e61f2f16acf63762cf599517b2285249da92db27cb52

set -eu
export DESK_PHONE_CONTRACT_SOURCE="$PWD/source.json"
export P1A_AGENT_WHEEL="$PWD/mediapilot-0.7.0-py3-none-any.whl" P1A_AGENT_WHEEL_SHA256=efd226ad0f182cf770d6e61f2f16acf63762cf599517b2285249da92db27cb52
export PATH="$HOME/.local/bin:$PATH"
export UV_INDEX_URL="${RBOX_MIRROR_PIP:-https://repo.huaweicloud.com/repository/pypi/simple}"
priv=$(mktemp -d)
uv venv --seed --python 3.12 "$priv/venv"
grep -Ev "^(torch|open_clip|huggingface|musicdl)" requirements-dev.txt > "$priv/deps.txt"
uv pip install --python "$priv/venv/bin/python" -r "$priv/deps.txt" "$P1A_AGENT_WHEEL"
export PATH="$priv/venv/bin:$PATH"
exec "$priv/venv/bin/python" -m pytest -vrA tests/test_p1a_installed_watch.py tests/test_p1a_studio_project_pick.py tests/test_phone_transfer.py tests/test_desk_connect.py tests/test_phone_pack.py

138 passed, 5 subtests passed in 62.62s，无跳过。

PASSED tests/test_p1a_installed_watch.py::test_public_ports_deliver_the_confirmed_job_and_read_authorized_receipt[0.7.0]
PASSED tests/test_p1a_installed_watch.py::test_once_connects_both_hooks_and_closes_the_fake_device[0.7.0]
PASSED tests/test_p1a_installed_watch.py::test_rejects_unverified_agent_before_selecting_a_project[0.7.0-old]
PASSED tests/test_p1a_installed_watch.py::test_rejects_unverified_agent_before_selecting_a_project[0.7.0-record]
PASSED tests/test_p1a_installed_watch.py::test_rejects_unverified_agent_before_selecting_a_project[0.7.0-shadow]
PASSED tests/test_p1a_installed_watch.py::test_rejects_unverified_agent_before_selecting_a_project[0.7.0-capability]
PASSED tests/test_p1a_installed_watch.py::test_rejects_unverified_agent_before_selecting_a_project[0.7.0-catalog]
