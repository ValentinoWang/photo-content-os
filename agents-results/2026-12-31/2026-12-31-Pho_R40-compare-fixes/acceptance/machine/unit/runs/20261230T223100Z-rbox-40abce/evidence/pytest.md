# Machine evidence

- Run ID: 20261230T223100Z-rbox-40abce
- Status: PASS
- Source identity: ba5fa16142f7ea6851a11d63258cb08b0cbee955
- Layer: machine/unit

## Execution

Recorded at: 2026-12-30T22:33:49.909862+00:00

## Command 1

```
rbox run . -- env FTR_CONNECT_SHOT_DIR=/tmp/pho-r40-card FTR_SHOT_DIR=/tmp/pho-r40-card .venv/bin/python -m pytest -q tests/test_library_text_page_ui.py tests/test_board_page_ui.py tests/test_desk_connect.py tests/test_script_frame_ui.py tests/test_script_page_ui.py tests/test_plan_page_ui.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=1s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=1s finish=0s Core=0s 总=4s
[rbox] sync(增量)：3107 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：06:30:42 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
......................                                                   [100%]
22 passed in 185.21s (0:03:05)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/3b4aa4d2b9b270d7820d8258d65c12d9/run-173027-48146-68a5a51c2a4249c79ad7fe6d8279c856.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
