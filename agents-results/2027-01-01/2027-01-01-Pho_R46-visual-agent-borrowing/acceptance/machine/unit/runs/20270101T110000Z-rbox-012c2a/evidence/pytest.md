# Machine evidence

- Run ID: 20270101T110000Z-rbox-012c2a
- Status: PASS
- Source identity: 012c2a749c4a4ec69bff92a6cd964980fa8e1aa7
- Layer: machine/unit

## Execution

Recorded at: 2027-01-01T11:01:10.834502+00:00

## Command 1

```
rbox run . -- bash -lc '.venv/bin/python -m pytest -q tests/test_direct_page_ui.py & a=$!; .venv/bin/python -m pytest -q tests/test_p0_llm_and_evidence.py tests/test_r276_direct_video.py tests/test_backend_hotspots_direct_dispatch.py tests/test_repository_safety.py & b=$!; wait $a; x=$?; wait $b && exit $x'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=2s compare=1s rsync=1s finish=1s Core=0s 总=5s
[rbox] sync(增量)：3198 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：18:59:25 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
.......................................................................... [ 80%]
.................                                                        [100%]
89 passed in 10.78s
.                                                                      [100%]
3 passed in 100.99s (0:01:40)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/74415652452f5124f245417969e385e8/run-055858-91651-7ee6b29f7d4847c5ae86b799aaa2a139.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
