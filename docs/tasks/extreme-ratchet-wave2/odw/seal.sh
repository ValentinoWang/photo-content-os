#!/bin/bash
# seal.sh <工作区> <项目名 photo-content-os|media> <起点 SHA> <init|check>
# 把工作区 HEAD 打成 git bundle，在 cnb-xr-3 克隆成带真实提交历史的冻结副本，用权威 extreme_harness 运行：
#   init ：ratchet-init --force，把生成的 quality/extreme-debt-baseline.json 拷回工作区（不提交，由调用方提交）
#   check：ratchet-check（退出码须 0）与 check-diff --range <起点>..HEAD --json（blocking_count 须 0）
# 本机只做 git bundle 与拷贝，不跑任何测试或探针。
set -euo pipefail
WT=$(cd "$1" && pwd); PROJ=$2; BASE=$3; MODE=$4
H=${XR_HOST:-cnb-xr-3}; NAME=seal-$(basename "$WT"); RD=/root/xr24-w2t2/seal/$NAME
B=$(mktemp -d)/$NAME.bundle
git -C "$WT" bundle create "$B" HEAD >/dev/null 2>&1
ssh -o BatchMode=yes "$H" "mkdir -p /root/xr24-w2t2/seal && rm -rf $RD $RD.bundle"
scp -q -o BatchMode=yes "$B" "$H:$RD.bundle"; rm -rf "$(dirname "$B")"
ssh -o BatchMode=yes "$H" "git clone -q $RD.bundle $RD && git -C $RD cat-file -e $BASE^{commit}"
PY="PYTHONPATH=/root/xr24-w2t2/_he_core /root/xr24-venv/bin/python3 -B /root/xr24-w2t2/_he_core/Core/scripts/quality/extreme_harness.py"
case "$MODE" in
  init)
    ssh -o BatchMode=yes "$H" "cd $RD && $PY ratchet-init --force --project $PROJ --project-root . && python3 -c 'import json; d=json.load(open(\"quality/extreme-debt-baseline.json\")); print(\"keys\", len(d[\"debtCounts\"]), \"totalDebt\", d[\"totalDebt\"])'"
    mkdir -p "$WT/quality"
    scp -q -o BatchMode=yes "$H:$RD/quality/extreme-debt-baseline.json" "$WT/quality/extreme-debt-baseline.json"
    echo "已拷回 $WT/quality/extreme-debt-baseline.json"
    ;;
  check)
    ssh -o BatchMode=yes "$H" "cd $RD && $PY ratchet-check --project $PROJ --project-root .; rc=\$?; echo ratchet-check rc=\$rc; $PY check-diff --project-root . --range $BASE..HEAD --json > /tmp/$NAME.diff.json; drc=\$?; python3 -c 'import json; d=json.load(open(\"/tmp/$NAME.diff.json\")); print(\"check-diff mode\", d.get(\"mode\"), \"blocking_count\", d[\"blocking_count\"])'; echo check-diff rc=\$drc; test \$rc = 0 && test \$drc = 0"
    ;;
  *) echo "MODE 只能是 init 或 check" >&2; exit 2 ;;
esac
