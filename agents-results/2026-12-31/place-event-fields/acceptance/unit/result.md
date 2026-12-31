# Machine evidence

- Run ID: pe1-1
- Status: PASS
- Source identity: 33ff925e775ea4e652e80108e3f69aab359b7548
- Layer: machine/unit

## Execution

Recorded at: 2026-12-31T23:44:59.869796+00:00

## Command 1

```
rbox run . -- bash -c 'set -u; d=$(mktemp -d); export d
one(){ .venv/bin/python -m pytest -q -p no:cacheprovider --basetemp="$d/t$(basename $1)" $1 >"$d/$(basename $1).log" 2>&1; c=$?; echo "$c" >>"$d/codes"; echo "PART $1 退出码 $c：$(tail -1 "$d/$(basename $1).log")"; [ $c = 0 ] || tail -60 "$d/$(basename $1).log"; }; export -f one
F=$(grep -lE "inbox_desk|inbox-put|inbox-peek|inbox-ask|pages/inbox|inbox_manifest|batch_note|archive_batch|rename_media_file|placeOrEvent|renamesheet" tests/test_*.py | sort -u)
n=$(echo "$F" | wc -l); echo "$F" | xargs -P 6 -I{} bash -c "one {}"
[ "$(wc -l < $d/codes)" = "$n" ] && ! grep -qv "^0$" "$d/codes"; r=$?; rm -rf "$d"; exit $r'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=1s Core=0s 总=3s
[rbox] sync(增量)：3180 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
PART tests/test_desk_runtime.py 退出码 0：21 passed in 8.01s
PART tests/test_footage_look_run.py 退出码 0：4 passed in 6.94s
PART tests/test_files_mend_walk.py 退出码 0：1 passed in 15.27s
PART tests/test_footage_models.py 退出码 0：15 passed in 9.83s
PART tests/test_footage_naming.py 退出码 0：26 passed in 15.11s
PART tests/test_asset_segment_actions.py 退出码 0：20 passed in 32.21s
PART tests/test_inbox_ask_ui.py 退出码 0：2 passed in 10.17s
PART tests/test_inbox_desk_api.py 退出码 0：24 passed in 9.08s
PART tests/test_files_page_ui.py 退出码 0：3 passed in 35.82s
PART tests/test_inbox_latest_batch.py 退出码 0：8 passed in 2.83s
PART tests/test_inbox_cut_ui.py 退出码 0：5 passed in 15.77s
PART tests/test_inbox_done_ui.py 退出码 0：2 passed in 14.54s
PART tests/test_home_page_ui.py 退出码 0：5 passed in 32.16s
PART tests/test_inbox_peek_ui.py 退出码 0：2 passed in 8.18s
PART tests/test_inbox_put_ui.py 退出码 0：2 passed in 18.08s
PART tests/test_inbox_hub_ui.py 退出码 0：2 passed in 23.83s
PART tests/test_media_common_io.py 退出码 0：26 passed in 0.45s
PART tests/test_media_manifest_contract.py 退出码 0：12 passed, 4 subtests passed in 0.62s
PART tests/test_missing_asset_index.py 退出码 0：6 passed in 1.23s
PART tests/test_openclaw_queue.py 退出码 0：15 passed in 0.98s
PART tests/test_page_class_names.py 退出码 0：5 passed in 0.56s
PART tests/test_photo_judgment.py 退出码 0：14 passed in 1.48s
PART tests/test_inbox_reading_ui.py 退出码 0：7 passed in 28.85s
PART tests/test_inbox_browser_walk.py 退出码 0：1 passed in 63.24s (0:01:03)
PART tests/test_project_files.py 退出码 0：11 passed in 4.37s
PART tests/test_plan_inbox_batches.py 退出码 0：13 passed in 14.20s
PART tests/test_photos_triage.py 退出码 0：53 passed, 18 subtests passed in 29.98s
PART tests/test_library_topics_ui.py 退出码 0：6 passed in 40.95s
PART tests/test_project_structure_v2.py 退出码 0：8 passed, 4 subtests passed in 12.01s
PART tests/test_sayline_ui.py 退出码 0：2 passed in 3.36s
PART tests/test_studio_approval_ui.py 退出码 0：1 passed in 11.26s
PART tests/test_inbox_random_break.py 退出码 0：1 passed in 77.06s (0:01:17)
PART tests/test_studio_home.py 退出码 0：6 passed in 11.21s
PART tests/test_take_assets.py 退出码 0：15 passed in 7.81s
PART tests/test_told_sentence.py 退出码 0：10 passed in 2.50s
PART tests/test_replica_boot.py 退出码 0：11 passed in 33.19s
PART tests/test_inbox_walkthrough.py 退出码 0：4 passed in 84.65s (0:01:24)
PART tests/test_settings_places_ui.py 退出码 0：4 passed in 33.76s
PART tests/test_renamesheet_ui.py 退出码 0：4 passed in 61.76s (0:01:01)
PART tests/test_video_triage.py 退出码 0：21 passed, 6 subtests passed in 82.14s (0:01:22)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/c5cebc193ec69bb45c707375ac58b021/run-184106-18067-f724680d951f4f95b7395509ca18fb91.log
{
  "status": "idle",
  "exit_code": 0
}
```
