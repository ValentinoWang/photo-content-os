# Machine evidence

- Run ID: phone-photos-1230b
- Status: PASS
- Source identity: 29b7deb09cf2a9bdad1e8f368693f9d0669cf12a
- Layer: machine/unit

## Execution

Recorded at: 2026-12-30T01:33:41.976330+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_phone_desk.py tests/test_photos_triage.py tests/test_photos_viewing.py tests/test_phone_transfer.py tests/test_phone_pack.py tests/test_phone_sync.py tests/test_phone_replay.py tests/test_photos_album_pull.py tests/test_phone_originals.py tests/test_phone_shortcut.py tests/test_phone_film.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=1s Core=0s 总=3s
[rbox] sync(增量)：3073 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：09:27:30 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
.........................................................................................s.............. [ 49%]
...........................s................................... [ 79%]
s..............................s.......... [100%]
205 passed, 4 skipped, 79 subtests passed in 370.10s (0:06:10)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/c3d88babe810b9a35e1e121262f0241a/run-202717-54083-561df996de4a46cc85b7ee91e789a3b5.log
{
  "status": "idle",
  "exit_code": 0
}
```
