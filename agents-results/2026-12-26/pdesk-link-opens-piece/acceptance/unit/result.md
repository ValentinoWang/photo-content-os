# Machine evidence

- Run ID: link-opens-522a3b0
- Status: PASS
- Source identity: 522a3b08db76f753d4e9a5953572f16bb39b544e
- Layer: machine/unit

## Execution

Recorded at: 2026-12-26T08:49:51.857580+00:00

## Command 1

```
rbox run . -- bash -c 'printf "%s\n" tests/test_projects_page_ui.py tests/test_files_storage_ui.py tests/test_mend_page_ui.py tests/test_library_page_ui.py tests/test_files_page_ui.py tests/test_home_page_ui.py tests/test_inbox_frame.py | xargs -P 4 -n 1 .venv/bin/python -m pytest -q -p no:cacheprovider'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=1s Core=0s 总=3s
[rbox] sync(增量)：3011 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：16:48:07 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
...........                                                                       [100%]
2 passed in 18.85s
...                                                                      [100%]
3 passed in 25.63s
.                                                                   [100%]
6 passed in 32.52s
........................                                                     [100%]
20 passed in 18.28s
.                                                                    [100%]
5 passed in 25.96s
.                                                                      [100%]
3 passed in 34.33s
.......                                                                [100%]
9 passed in 102.40s (0:01:42)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/5e1aa3c6b197b92bb166f53e4151da09/run-164754-12942-ea5b0b793554429b8194b9852be3e300.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
