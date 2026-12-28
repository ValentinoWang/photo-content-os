# Machine evidence

- Run ID: pair-copy-01
- Status: PASS
- Source identity: 6c941c01e22af1e0ed61025cd2b99ab545d2e41f
- Layer: machine/unit

## Execution

Recorded at: 2026-12-28T03:37:26.151360+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_settings_device_ui.py tests/test_full_suite_schedule.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=0s compare=1s rsync=0s finish=0s Core=0s 总=1s
[rbox] sync(增量)：3038 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：11:37:13 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
........................                                                 [100%]
24 passed in 10.81s
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/822cccd255d309a26a57874d8d3036c8/run-113702-75754-cf323e9b917141b883449af7784023c5.log
{
  "status": "idle",
  "exit_code": 0
}
```
