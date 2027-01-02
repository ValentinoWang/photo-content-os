# Machine evidence

- Run ID: 20270102T053627Z-rbox-r49
- Status: PASS
- Source identity: 3e5c647da96264915c6fefdb8fe0c27ef5c81044
- Layer: machine/unit

## Execution

Recorded at: 2027-01-02T05:42:09.838303+00:00

## Command 1

```
rbox run . -- bash -lc '.venv/bin/python -m pytest -q tests/test_people_wire.py tests/test_people_inbox.py tests/test_people_sync.py & a=$!; .venv/bin/python -m pytest -q tests/test_desk_people_e2e.py tests/test_desk_people_format.py tests/test_desk_people_gallery.py tests/test_desk_people_plugins.py tests/test_desk_people_roster.py tests/test_phone_pack.py tests/test_phone_desk.py & b=$!; .venv/bin/python -m pytest -q tests/test_phone_sync.py tests/test_phone_transfer.py tests/test_phone_archive.py & c=$!; .venv/bin/python -m pytest -q tests/test_photo_judgment.py tests/test_photos_triage.py tests/test_photos_viewing.py tests/test_info_archive.py & d=$!; r=0; for x in $a $b $c $d; do wait $x || r=1; done; exit $r'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=1s 清单(git)=0s 清单(哈希)=3s compare=4s rsync=1s finish=1s Core=0s 总=10s
[rbox] sync(换路径打底)：3251 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 1.25s
Installed 40 packages in 23ms
 + attrs==26.2.0
 + certifi==2026.11.20
 + cffi==2.1.1
 + charset-normalizer==3.5.3
 + click==8.2.2
 + cryptography==46.0.7
 + filelock==4.7.0
 + fsspec==2026.9.0
 + gmssl==3.2.2
 + hf-xet==1.8.2
 + huggingface-hub==0.34.4
 + idna==3.22
 + imageio==2.39.0
 + iniconfig==2.3.1
 + jsonschema==4.26.0
 + jsonschema-specifications==2025.9.1
 + numpy==2.2.6
 + opencv-python-headless==4.12.0.88
 + opentimelineio==0.18.1
 + packaging==26.4
 + pillow==12.1.1
 + pillow-heif==1.1.1
 + platformdirs==4.16.0
 + pluggy==1.7.0
 + pycparser==3.13
 + pycryptodomex==3.24.2
 + pygments==2.21.1
 + pyjianyingdraft==0.2.6
 + pymediainfo==8.0.0
 + pysocks==1.7.1
 + pytest==9.1.1
 + pyyaml==6.0.3
 + qrcode==8.2
 + referencing==0.37.0
 + requests==2.34.2
 + rpds-py==2026.12.2
 + scenedetect==0.6.7.1
 + tqdm==4.70.2
 + typing-extensions==4.16.0
 + urllib3==2.8.1
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：13:37:39 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
...................................................................................................                              [100%]
43 passed in 7.00s
.................................................... [ 48%]
............................................s.......................................                  [100%]
54 passed, 1 skipped in 78.96s (0:01:18)
........ [ 74%]
........ [ 88%]
.........                                                                 [100%]
72 passed, 8 subtests passed in 140.41s (0:02:20)
.............................                                    [100%]
119 passed, 62 subtests passed in 259.21s (0:04:19)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/5c332bf74d808e1110b192c9084e2903/run-003632-59268-d3ef730402a34a5093e76c8e9ff79b81.log
{"schema": "rbox-task/v1", "request_id": "rbox-62e75528c78543faa9208163ef81088a", "lease_id": "lease-218c1a79d4dc43d086d997f666f783b0", "generation": 1, "task_id": "run-003632-59268-d3ef730402a34a5093e76c8e9ff79b81", "host": "hed-218c1a79d4dc-g1", "log": "/home/ubuntu/.prbox/requests/5c332bf74d808e1110b192c9084e2903/run-003632-59268-d3ef730402a34a5093e76c8e9ff79b81.log", "exit_code": 0}
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
