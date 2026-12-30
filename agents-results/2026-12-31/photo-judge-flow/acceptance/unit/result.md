# Machine evidence

- Run ID: 20261230T230800Z-rbox-judge2
- Status: PASS
- Source identity: ea930e497df9ec8df5e88e586d950d0264f82887
- Layer: machine/unit

## Execution

Recorded at: 2026-12-30T23:16:52.174728+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_photo_judgment.py tests/test_photo_judge_eval.py tests/test_photos_folder.py tests/test_photos_triage.py tests/test_photos_viewing.py tests/test_phone_desk.py tests/test_phone_pack.py tests/test_phone_sync.py tests/test_phone_transfer.py tests/test_phone_originals.py tests/test_phone_replay.py tests/test_footage_naming.py tests/test_footage_tiers.py tests/test_footage_models.py tests/test_inbox_desk_api.py tests/test_archive_project.py tests/test_archive_rename.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=0s Core=0s 总=2s
[rbox] sync(增量)：3128 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：07:08:19 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
.................................................................. [ 20%]
..............................................................................................s [ 50%]
............................s........................................... [ 73%]
.....................................................................................                                                    [100%]
316 passed, 2 skipped, 63 subtests passed in 499.45s (0:08:19)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/660b8749a286257a7e67c64994e289da/run-180804-1205-835212a5182d4ff99896d6e8323841ff.log
{
  "status": "released",
  "exit_code": 0
}
```
