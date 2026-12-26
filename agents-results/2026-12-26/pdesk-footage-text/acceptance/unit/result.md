# Machine evidence

- Run ID: footage-text-f6b3841
- Status: PASS
- Source identity: f6b3841949083f213612be36090e36d791d9b9e2
- Layer: machine/unit

## Execution

Recorded at: 2026-12-26T11:35:30.288425+00:00

## Command 1

```
rbox run . -- bash -c 'printf "%s\n" tests/test_trip_text_open.py tests/test_trip_text_send.py tests/test_trip_text.py tests/test_clipview_ui.py tests/test_library_page_ui.py tests/test_library_text_page_ui.py tests/test_projects_page_ui.py tests/test_desktop_openapi_route_sync.py tests/test_page_class_names.py | xargs -P 4 -n 1 .venv/bin/python -m pytest -q -p no:cacheprovider'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=3s rsync=0s finish=1s Core=0s 总=5s
[rbox] sync(换路径打底)：3037 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 278ms
Installed 40 packages in 23ms
 + attrs==26.1.0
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
 + pycparser==3.12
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
[rbox] 排队 heavy：19:34:41 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
...................                                                                     [100%]
4 passed in 9.25s
......                                                                   [100%]
6 passed in 15.24s
....                                                                  [100%].
7 passed in 17.41s
..                                                                 [100%]
8 passed in 21.47s
....                                                                     [100%]
4 passed in 0.43s
.....                                                                    [100%]
5 passed in 0.51s
...                                                                       [100%]
2 passed in 18.00s
..                                                                   [100%]
6 passed in 29.50s
..                                                                   [100%]
6 passed in 30.04s
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/dcaa7b321efdf172bbee01a293be5edf/run-193424-72032-abfa77a657014dfd9bb4c59bdcd384a8.log
{
  "status": "idle",
  "exit_code": 0
}
```
