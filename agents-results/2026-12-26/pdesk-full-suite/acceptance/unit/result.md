# Machine evidence

- Run ID: full-suite-9908f09
- Status: PASS
- Source identity: 9908f096a4625d06c51de992d7e4f760916a176f
- Layer: machine/unit

## Execution

Recorded at: 2026-12-26T07:42:39.282386+00:00

## Command 1

```
rbox run . -- bash -c 'printf "%s\n" tests/test_script_sync_real.py tests/test_cut_page_ui.py tests/test_r226_drafts.py tests/test_files_storage_ui.py tests/test_r282_handoff.py tests/test_returned_media.py tests/test_r277_boxes.py tests/test_pf_video_pipeline.py tests/test_full_suite_schedule.py tests/test_llm_creative_scripts.py tests/test_obsidian_doc_sync.py tests/test_p1_openclaw_bridge.py tests/test_p2_project_store.py tests/test_pipeline_backends.py tests/test_r227_audio.py tests/test_r227_preview.py tests/test_r275_work_delete.py tests/test_r283_frontend.py tests/test_wave2_tool_atomic_writes.py  | xargs -P 5 -n 1 .venv/bin/python -m pytest -q -p no:cacheprovider'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=1s finish=0s Core=0s 总=3s
[rbox] sync(增量)：3008 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：15:39:00 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
..................................................                                                                      [100%].
3 passed in 24.04s
...........................             [100%]
60 passed in 35.75s
............                                                                [100%]
9 passed in 24.21s
....                                                                       [100%]
2 passed in 20.46s
......s..                                                     [100%]
20 passed in 61.97s (0:01:01)
...                                                            [100%]
3 passed, 10 subtests passed in 0.11s
s...........                                                                 [100%]
7 passed, 1 skipped in 0.88s
.................                                                     [100%]
20 passed in 5.88s
..................                                                       [100%]
18 passed in 0.42s
.......................s                                                    [100%]
20 passed, 1 skipped in 2.59s
......................................................                                                        [100%]
16 passed, 1 skipped in 20.61s
.................                                                             [100%]
8 passed, 4 subtests passed in 8.54s
.......................................        [100%]........s..
65 passed in 7.25s
.s                                      [100%]
33 passed, 2 skipped in 3.07s
..                                                                       [100%]
2 passed in 0.11s
.....                                                                    [100%]
5 passed in 0.31s
...                                                            [100%]
13 passed in 8.33s
...                                                                      [100%]
3 passed in 168.76s (0:02:48)
....                                                                    [100%]
5 passed in 199.32s (0:03:19)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/adfc90c222c077650039c037ca5935e2/run-153846-63005-a4f9eee8b2184dadbb4e7600051151b9.log
{
  "status": "released",
  "exit_code": 0
}
```
