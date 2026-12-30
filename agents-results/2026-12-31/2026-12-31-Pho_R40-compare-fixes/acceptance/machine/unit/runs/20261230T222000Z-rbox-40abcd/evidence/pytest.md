# Machine evidence

- Run ID: 20261230T222000Z-rbox-40abcd
- Status: PASS
- Source identity: fb06d2efcb05f2d56f2e47c4c8cad3bfa9b0979f
- Layer: machine/unit

## Execution

Recorded at: 2026-12-30T22:28:01.214514+00:00

## Command 1

```
rbox run . -- env FTR_CONNECT_SHOT_DIR=/tmp/pho-r40-card FTR_SHOT_DIR=/tmp/pho-r40-card .venv/bin/python -m pytest -q tests/test_library_text_page_ui.py tests/test_board_page_ui.py tests/test_desk_connect.py tests/test_script_frame_ui.py tests/test_script_page_ui.py tests/test_plan_page_ui.py
```

Execution target: rbox

Exit code: 0

```
rbox: 排队中，已等 0 分钟：在等：预留机器尚未就绪；阿里云渠道已停用；腾讯云 CNB规格不符；固定机暂不可用；能否自己好还不确定（中途被打断就在原命令前加 RBOX_REQUEST_ID=rbox-cd0bd0e2c884436c939a7c9e712da8e9 RBOX_QUEUE_RESUME=1）
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=0s Core=0s 总=2s
[rbox] sync(增量)：3107 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：06:24:52 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
......................                                                   [100%]
22 passed in 186.84s (0:03:06)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/cddbdfe88c3da9d9a098914e04f32656/run-172419-19908-4bff4c082f5c4aa5b795605ce5531896.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
