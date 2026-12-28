# Machine evidence

- Run ID: wheel-050-2342
- Status: PASS
- Source identity: 42bbcffe9dbe635c793c561bbc85506c2e775674
- Layer: machine/unit

## Execution

Recorded at: 2026-12-28T15:43:49.035292+00:00

## Command 1

```
rbox run . -- bash docs/tasks/2026-12-28-wheel-041/verify-with-live-wheel.sh tests/test_p1a_installed_watch.py tests/test_openclaw_video_execution.py tests/test_p1a_studio_project_pick.py tests/test_backend_hotspots_concat_recovery.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] Core 技能已同步
[rbox] Core 外部依赖内容未变，跳过传输
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=2s rsync=0s finish=0s Core=1s 总=4s
[rbox] sync(增量)：3043 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：23:43:03 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
/tmp/pw.BYB84J/mediapilot-0.4.1-py3-none-any.whl: OK
Resolved 25 packages in 173ms
Prepared 1 package in 3ms
Uninstalled 1 package in 0.50ms
Installed 19 packages in 4ms
 + annotated-types==0.8.0
 + anyio==4.16.0
 + dnspython==2.7.0
 + h11==0.16.0
 + httpcore==1.0.9
 + httpx==0.28.1
 + jaraco-classes==3.4.0
 + jaraco-context==6.1.2
 + jaraco-functools==4.6.0
 + jeepney==0.9.0
 + keyring==25.6.0
 + mediapilot==0.4.1 (from file:///tmp/pw.BYB84J/mediapilot-0.4.1-py3-none-any.whl)
 + more-itertools==11.2.1
 - packaging==26.4
 + packaging==26.2
 + pydantic==2.11.7
 + pydantic-core==2.33.2
 + rfc3986==2.0.0
 + secretstorage==3.5.0
 + typing-inspection==0.4.5
........................................................................ [ 58%]
....................................................      [100%]
124 passed, 15 subtests passed in 42.99s
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/220a8ebe3e9157c1b83ff18b1fbadc01/run-234248-99366-041383004bd24eeabe0392d63120e41a.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
