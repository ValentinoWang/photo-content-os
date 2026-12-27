# Machine evidence

- Run ID: desk-script-sync-01
- Status: PASS
- Source identity: 26b4a99380e8b02f9ef815a8319a6cfdb12bcc28
- Layer: machine/unit

## Execution

Recorded at: 2026-12-27T01:20:48.785375+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_planning_desk_port.py tests/test_desk_sheet.py tests/test_script_ai.py tests/test_script_flow.py tests/test_script_sync_server.py tests/test_script_http_contract.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=0s compare=2s rsync=0s finish=0s Core=0s 总=2s
[rbox] sync(增量)：3036 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：09:19:17 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
........................................................................ [ 36%]
........................................................................ [ 72%]
.......................................................                  [100%]
199 passed in 88.26s (0:01:28)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/118a96b62c644a114d5c1db913dd7b99/run-091905-64318-b3b5be4f31f649ad9520fa232bd931cf.log
{
  "status": "idle",
  "exit_code": 0
}
```
