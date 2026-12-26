# Machine evidence

- Run ID: chat-dock-d24260c
- Status: PASS
- Source identity: d24260c8ce983ca2ce8543e9ef2779688ac1385a
- Layer: machine/unit

## Execution

Recorded at: 2026-12-26T05:31:52.066262+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_script_frame_ui.py tests/test_script_page_ui.py tests/test_board_page_ui.py tests/test_plan_page_ui.py tests/test_page_class_names.py tests/test_full_checklist_acceptance.py tests/test_repository_privacy.py tests/test_cut_page_ui.py tests/test_direct_film_ui.py tests/test_direct_make_ui.py tests/test_direct_page_ui.py tests/test_files_mend_walk.py tests/test_files_page_ui.py tests/test_files_storage_ui.py tests/test_home_page_ui.py tests/test_inbox_cut_ui.py tests/test_inbox_done_ui.py tests/test_inbox_put_ui.py tests/test_library_topics_ui.py tests/test_mend_page_ui.py tests/test_music_page_ui.py 
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=1s finish=1s Core=0s 总=4s
[rbox] sync(增量)：3003 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：13:16:27 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
............................................. [ 49%]
..............................................                           [100%]
91 passed, 27 subtests passed in 921.33s (0:15:21)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/42b26c648413b2437c70286c1da1e32c/run-131612-83843-2619dc24db03445d8733f703320fc292.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
