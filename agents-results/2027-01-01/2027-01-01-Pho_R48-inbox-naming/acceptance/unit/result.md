# Machine evidence

- Run ID: 20270102T045951Z-rbox-r48b
- Status: PASS
- Source identity: 16b0ef700afb81fec1a59ab1fdb497477ccf66c4
- Layer: machine/unit

## Execution

Recorded at: 2027-01-02T05:05:55.062065+00:00

## Command 1

```
rbox run . -- bash -lc '.venv/bin/python -m pytest -q tests/test_phone_archive.py tests/test_phone_desk.py tests/test_phone_pack.py tests/test_phone_replay.py & a=$!; .venv/bin/python -m pytest -q tests/test_phone_sync.py tests/test_phone_transfer.py tests/test_photo_judgment.py tests/test_photos_triage.py & b=$!; .venv/bin/python -m pytest -q tests/test_board_arrange.py tests/test_photos_viewing.py tests/test_told_sentence.py tests/test_info_archive.py & c=$!; .venv/bin/python -m pytest -q tests/test_desk_naming.py tests/test_inbox_desk_api.py tests/test_inbox_peek_ui.py tests/test_inbox_put_ui.py tests/test_content_os_v2_document_links.py tests/test_p1_template_portability.py & d=$!; r=0; for p in $a $b $c $d; do wait $p || r=1; done; exit $r'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=1s 清单(哈希)=2s compare=2s rsync=0s finish=0s Core=0s 总=5s
[rbox] sync(增量)：3224 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：13:00:57 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
................................................................................................................... [ 83%]
...sss........                                                           [100%]
83 passed, 3 skipped in 36.67s
.............................s.................................................. [ 61%]
............................................               [100%]
111 passed, 1 skipped, 18 subtests passed in 92.90s (0:01:32)
...................................................s...........  [100%]
62 passed, 1 skipped, 8 subtests passed in 258.53s (0:04:18)
..............................                [100%]
85 passed, 44 subtests passed in 287.29s (0:04:47)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/0e1c3daea1d53ac80e21c215e01fd630/run-235957-97635-3946fea2de9147b7b4b895f2cd249eab.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
