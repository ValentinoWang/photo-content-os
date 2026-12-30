# Machine evidence

- Run ID: desktop-060-1230a
- Status: PASS
- Source identity: a899277c7c624feefae067c5c884f05a7889cd6e
- Layer: machine/unit

## Execution

Recorded at: 2026-12-30T03:43:38.835218+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_phone_desk.py tests/test_photos_triage.py tests/test_photos_viewing.py tests/test_phone_transfer.py tests/test_phone_pack.py tests/test_phone_sync.py tests/test_phone_replay.py tests/test_photos_album_pull.py tests/test_phone_originals.py tests/test_phone_shortcut.py tests/test_phone_film.py tests/test_trip_text_send.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] Core 技能已同步
[rbox] Core 外部依赖内容未变，跳过传输
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=0s Core=2s 总=4s
[rbox] sync(增量)：3073 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：11:35:35 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
..........................................................................................s............. [ 47%]
.............................s................................. [ 76%]
..s..............................s........ [ 95%]
..........                                                               [100%]
215 passed, 4 skipped, 79 subtests passed in 480.73s (0:08:00)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/4d6835a874cba5b7d7253c3e0fb7515e/run-223521-68793-1fbcbdb7823a4eebbcb2fd4d536557ba.log
{
  "status": "idle",
  "exit_code": 0
}
```
