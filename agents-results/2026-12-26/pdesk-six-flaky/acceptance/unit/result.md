# Machine evidence

- Run ID: six-flaky-b018adc
- Status: PASS
- Source identity: b018adc9f6c666f3fb374bd7dec3fa1f5a44cd64
- Layer: machine/unit

## Execution

Recorded at: 2026-12-26T12:31:09.641111+00:00

## Command 1

```
rbox run . -- bash -c 'printf "%s\n" tests/test_archive_project.py tests/test_archive_rename.py tests/test_archive_replica.py tests/test_asset_facts.py tests/test_asset_segment_actions.py tests/test_asset_tag_categories.py tests/test_asset_topics.py tests/test_backend_hotspots_direct_render.py tests/test_boot_with_broken_data.py tests/test_content_os_v2_document_links.py tests/test_desk_sheet.py tests/test_direct_film_ui.py tests/test_direct_film.py tests/test_direct_make_ui.py tests/test_direct_page_ui.py tests/test_direct_video_f7_f8.py tests/test_error_reasons.py tests/test_files_page_ui.py tests/test_home_page_ui.py tests/test_inbox_browser_walk.py tests/test_inbox_desk_api.py tests/test_inbox_hub_ui.py tests/test_inbox_latest_batch.py tests/test_inbox_random_break.py tests/test_inbox_walkthrough.py tests/test_missing_asset_index.py tests/test_pf2_derivatives.py tests/test_project_files.py tests/test_r276_direct_media.py tests/test_relay_first_ui.py tests/test_relay_open.py tests/test_relay_page_ui.py tests/test_renamesheet_ui.py tests/test_replica_boot.py tests/test_script_ai.py tests/test_script_flow.py tests/test_script_http_contract.py tests/test_script_sheet.py tests/test_script_sync_real.py tests/test_script_sync_server.py tests/test_scripts_import_modes.py tests/test_settings_places_ui.py tests/test_speech_run.py tests/test_storyboard_table.py tests/test_studio_home.py tests/test_take_assets.py tests/test_told_sentence.py tests/test_video_render.py  | xargs -P 6 -n 1 .venv/bin/python -m pytest -q -p no:cacheprovider'
```

Execution target: rbox

Exit code: 0

```
41 passed in 23.50s
....... [100%].............
7 passed, 1728 subtests passed in 0.51s
...........                                                  [100%]....
23 passed in 6.65s
.                                                                  [100%]
7 passed in 34.99s
.                                                                      [100%]
3 passed in 43.52s
.....................                                                      [100%]
19 passed in 9.06s
....                                                                      [100%]
3 passed in 36.40s
.                                                                    [100%]
5 passed in 31.15s
........                                                                 [100%]
8 passed in 2.74s
.                                                                       [100%]
2 passed in 20.95s
......                                                                   [100%]
6 passed in 1.26s
.....                                                                    [100%]
5 passed in 0.55s
..............                                                              [100%]
11 passed in 4.83s
.                                                                    [100%]
5 passed in 69.66s (0:01:09)
..........                                                                 [100%]
8 passed in 14.44s
.                                                                        [100%]
1 passed in 64.02s (0:01:04)
............                                                                      [100%]
3 passed in 108.37s (0:01:48)
................                                                                        [100%]
1 passed in 88.71s (0:01:28)
......                                                                     [100%]
4 passed in 93.56s (0:01:33)
...........................................                                [100%]
41 passed in 8.42s
....                                                                 [100%].
8 passed in 85.31s (0:01:25)
..................                                                           [100%]..
14 passed in 7.99s
.........                                                             [100%]..
12 passed in 82.43s (0:01:22)
......                                                         [100%]
16 passed in 1.98s
......                                                              [100%]
11 passed in 33.06s
......................                                                           [100%]
14 passed in 1.89s
..                                                                     [100%]
4 passed in 64.20s (0:01:04)
...                                                            [100%]
13 passed in 12.91s
.............                                                              [100%]
11 passed in 4.65s
........                                                                    [100%]
5 passed in 40.48s
.......                                                                   [100%]
6 passed in 11.26s
...............                                                                 [100%]
8 passed in 2.51s
..............                                                          [100%]
15 passed in 9.54s
.                                                                     [100%]
4 passed in 33.99s
...                                                           [100%]
14 passed in 128.65s (0:02:08)
.................................                                                                    [100%]
5 passed in 248.49s (0:04:08)
......                                             [100%]
18 passed, 10 subtests passed in 236.45s (0:03:56)
...                                        [100%]
33 passed in 264.76s (0:04:24)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/1dbff89eebc8f1baf9c337c2f347fdf7/run-202256-35137-29c062507fef460185290483fcbd261c.log
{
  "status": "idle",
  "exit_code": 0
}
```
