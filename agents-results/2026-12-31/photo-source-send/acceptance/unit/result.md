# Machine evidence

- Run ID: s2
- Status: PASS
- Source identity: 61f5f1908a2ebc7d227bdf31260b3a85c165de1b
- Layer: machine/unit

## Execution

Recorded at: 2026-12-31T03:50:14.111071+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_phone_pack.py tests/test_phone_transfer.py tests/test_phone_replay.py tests/test_phone_desk.py tests/test_phone_sync.py tests/test_photos_folder.py tests/test_desk_connect.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=1s Core=0s 总=3s
[rbox] sync(增量)：3138 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：11:45:32 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
...............s......................s............................ [ 70%]
............................                                             [100%]
93 passed, 2 skipped, 5 subtests passed in 279.39s (0:04:39)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/633385fef2af64deca144a8984af27cb/run-224519-86847-58b2656ba1b6484e93bd1eccda5d2264.log
{
  "status": "idle",
  "exit_code": 0
}
```
