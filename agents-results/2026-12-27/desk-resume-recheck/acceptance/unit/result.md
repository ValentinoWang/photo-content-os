# Machine evidence

- Run ID: desk-resume-recheck-01
- Status: PASS
- Source identity: 3ec27306cd2d80cb0662761c934191bb8801897a
- Layer: machine/unit

## Execution

Recorded at: 2026-12-27T02:00:11.346012+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_shots_desk_api.py::test_resume_without_approval_or_after_recut_requires_428
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=0s compare=1s rsync=1s finish=1s Core=0s 总=3s
[rbox] sync(增量)：3036 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：09:59:04 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
.                                                                        [100%]
1 passed in 11.99s
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/3673dd760bc898d517f2e7b1a2d1dad2/run-095851-69618-b2596b2de7bd4e4b849aa9de16498224.log
{
  "status": "idle",
  "exit_code": 0
}
```

## Command 2

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_shots_desk_api.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=0s Core=0s 总=2s
[rbox] sync(增量)：3036 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：09:59:29 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
........                                                                 [100%]
8 passed in 39.69s
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/57b0cd44fe5d1be48d5afcc05b87c94d/run-095917-70826-30cb5a3ec9ae4099ac4355344932bee1.log
{
  "status": "idle",
  "exit_code": 0
}
```
