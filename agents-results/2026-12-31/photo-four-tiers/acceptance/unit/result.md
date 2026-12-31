# Machine evidence

- Run ID: pft-3-1
- Status: PASS
- Source identity: 9667c46a1fcfd0e49a40de2e07bc4260d91fd7f8
- Layer: machine/unit

## Execution

Recorded at: 2026-12-31T19:12:37.345515+00:00

## Command 1

```
rbox run . -- bash -c 'set -u; d=$(mktemp -d); export d
one() { .venv/bin/python -m pytest -q -p no:cacheprovider --basetemp="$d/t-$1" $(echo "$2" | tr "," " ") >"$d/$1.log" 2>&1; echo $? >"$d/$1.code"; }; export -f one
printf "%s\n" "a tests/test_photos_viewing.py" "b tests/test_photos_triage.py" "c tests/test_phone_desk.py,tests/test_phone_pack.py,tests/test_phone_sync.py" "f tests/test_phone_replay.py" "d tests/test_video_triage.py,tests/test_photo_judge_eval.py,tests/test_photo_viewers.py,tests/test_photo_judgment.py" "e tests/test_desk_connect.py,tests/test_phone_transfer.py,tests/test_trip_text_history.py,tests/test_p1a_installed_watch.py::test_rejects_unsupported_0_10_0_wheel_version" | xargs -P 6 -L1 bash -c "one \$0 \$1"
rc=0; n=0; for k in a b c d e f; do c=$(cat "$d/$k.code" 2>/dev/null || echo 9); echo "== $k exit code $c: $(grep -aE " passed| failed" "$d/$k.log" | tail -1)"; [ "$c" = 0 ] && n=$((n+1)) || { rc=1; tail -30 "$d/$k.log"; }; done
[ $n = 6 ] && echo "$n passed"; rm -rf "$d"; exit $rc'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=1s finish=0s Core=0s 总=3s
[rbox] sync(增量)：3171 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：03:07:36 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
== a exit code 0: 44 passed, 44 subtests passed in 297.48s (0:04:57)
== b exit code 0: 53 passed, 10 subtests passed in 31.29s
== c exit code 0: 60 passed, 5 subtests passed in 246.01s (0:04:06)
== d exit code 0: 59 passed, 18 subtests passed in 195.18s (0:03:15)
== e exit code 0: 32 passed, 1 skipped in 28.22s
== f exit code 0: 7 passed, 1 skipped in 113.15s (0:01:53)
6 passed
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/678297c74bbe78b669fe6afa00bc8474/run-140720-1143-df9fbfbd496748cf8c46d098fe56ea85.log
{
  "status": "idle",
  "exit_code": 0
}
```
