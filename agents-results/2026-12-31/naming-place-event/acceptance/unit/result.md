# Machine evidence

- Run ID: nm-1-1
- Status: PASS
- Source identity: 73adc446ce9aa532dc00d958af9a670d3da5f342
- Layer: machine/unit

## Execution

Recorded at: 2026-12-31T20:59:10.966085+00:00

## Command 1

```
rbox run . -- bash -c 'set -u; d=$(mktemp -d); export d
one(){ .venv/bin/python -m pytest -q -p no:cacheprovider --basetemp="$d/t$(basename $1)" $1 >"$d/$(basename $1).log" 2>&1; c=$?; echo "$c" >>"$d/codes"; echo "PART $1 退出码 $c：$(tail -1 "$d/$(basename $1).log")"; [ $c = 0 ] || tail -40 "$d/$(basename $1).log"; }; export -f one
F=$( (ls tests/test_photos_triage.py tests/test_photos_viewing.py tests/test_video_triage.py tests/test_phone_pack.py tests/test_phone_replay.py tests/test_footage_naming.py; grep -lE "rename_media_file|archive_rename|archive_batch|terminology|project-materials|file-rename-prompt|validate_media_decisions" tests/test_*.py) | sort -u)
n=$(echo "$F" | wc -l); echo "$F" | xargs -P 6 -I{} bash -c "one {}"
[ "$(wc -l < $d/codes)" = "$n" ] && ! grep -qv "^0$" "$d/codes"; r=$?; rm -rf "$d"; exit $r'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=1s 清单(git)=0s 清单(哈希)=0s compare=1s rsync=1s finish=1s Core=0s 总=4s
[rbox] sync(增量)：3175 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：04:53:58 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
PART tests/test_archive_project.py 退出码 0：19 passed in 2.27s
PART tests/test_content_os_v2_document_links.py 退出码 0：7 passed, 3 skipped in 0.46s
PART tests/test_archive_replica.py 退出码 0：21 passed in 5.05s
PART tests/test_asset_tag_categories.py 退出码 0：14 passed in 5.48s
PART tests/test_asset_facts.py 退出码 0：12 passed in 7.49s
PART tests/test_error_reasons.py 退出码 0：23 passed in 7.88s
PART tests/test_fetch_asset.py 退出码 0：11 passed, 2 subtests passed in 6.53s
PART tests/test_archive_rename.py 退出码 0：29 passed, 10 subtests passed in 12.52s
PART tests/test_footage_look_run.py 退出码 0：4 passed in 7.17s
PART tests/test_footage_models.py 退出码 0：15 passed in 9.75s
PART tests/test_inbox_desk_api.py 退出码 0：19 passed in 8.10s
PART tests/test_footage_naming.py 退出码 0：26 passed in 14.79s
PART tests/test_asset_segment_actions.py 退出码 0：20 passed in 30.79s
PART tests/test_media_common_io.py 退出码 0：26 passed in 0.37s
PART tests/test_media_manifest_contract.py 退出码 0：12 passed, 4 subtests passed in 0.56s
PART tests/test_missing_asset_index.py 退出码 0：6 passed in 1.18s
PART tests/test_p1_template_portability.py 退出码 0：4 passed in 0.09s
PART tests/test_p2_photo_remaining.py 退出码 0：6 passed in 0.18s
PART tests/test_p5_local_prompts.py 退出码 0：6 passed in 0.22s
PART tests/test_files_page_ui.py 退出码 0：3 passed in 34.98s
PART tests/test_phone_pack.py 退出码 0：17 passed, 5 subtests passed in 6.95s
PART tests/test_inbox_hub_ui.py 退出码 0：2 passed in 21.91s
PART tests/test_photo_judgment.py 退出码 0：14 passed in 1.60s
PART tests/test_inbox_browser_walk.py 退出码 0：1 passed in 57.42s
PART tests/test_photos_triage.py 退出码 0：53 passed, 18 subtests passed in 29.06s
PART tests/test_project_files.py 退出码 0：11 passed in 4.13s
PART tests/test_inbox_random_break.py 退出码 0：1 passed in 68.65s (0:01:08)
PART tests/test_inbox_walkthrough.py 退出码 0：4 passed in 76.71s (0:01:16)
PART tests/test_replica_boot.py 退出码 0：11 passed in 32.74s
PART tests/test_told_sentence.py 退出码 0：8 passed in 2.11s
PART tests/test_take_assets.py 退出码 0：15 passed in 6.27s
PART tests/test_work_copies.py 退出码 0：14 passed in 8.40s
PART tests/test_settings_places_ui.py 退出码 0：4 passed in 34.00s
PART tests/test_renamesheet_ui.py 退出码 0：4 passed in 62.13s (0:01:02)
PART tests/test_phone_replay.py 退出码 0：7 passed, 1 skipped in 97.60s (0:01:37)
PART tests/test_video_triage.py 退出码 0：21 passed, 6 subtests passed in 89.45s (0:01:29)
PART tests/test_photos_viewing.py 退出码 0：44 passed, 44 subtests passed in 264.05s (0:04:24)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/263aeb5adf9977fefdf665366fdea8ce/run-155343-89786-2c17af0076964257a6640ad03c8fab1e.log
{
  "status": "idle",
  "exit_code": 0
}
```
