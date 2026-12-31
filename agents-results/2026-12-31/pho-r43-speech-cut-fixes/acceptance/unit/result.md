# Machine evidence

- Run ID: r43-0851
- Status: PASS
- Source identity: 8aa6c367b0d75c1973d51e79613de0762a36bf46
- Layer: machine/unit

## Execution

Recorded at: 2026-12-31T14:06:27.718436+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_speech_run.py tests/test_speech_first.py tests/test_transcript_to_srt.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] Core 技能内容未变，跳过传输
[rbox] Core 外部依赖内容未变，跳过传输
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=2s rsync=1s finish=1s Core=1s 总=6s
[rbox] sync(镜像底稿打底)：3152 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 369ms
Installed 40 packages in 99ms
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
[rbox] 排队 heavy：21:51:43 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
........................................................................ [ 69%]
................................                                         [100%]
104 passed in 506.82s (0:08:26)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/4d4d7ce9de0e8a361d8625dbb21076fc/run-085124-34552-f29f011efa6d41c9ab4e444409bfbabe.log
{
  "status": "idle",
  "exit_code": 0
}
```

## Command 2

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_spoken_batch_roughcut.py tests/test_concat_studio_alignment.py tests/test_relay_open.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=1s 清单(git)=0s 清单(哈希)=0s compare=6s rsync=0s finish=1s Core=0s 总=8s
[rbox] sync(换路径打底)：3152 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 1.35s
Installed 40 packages in 29ms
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
[rbox] 排队 heavy：22:00:32 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
......................................                                   [100%]
38 passed in 126.45s (0:02:06)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/19641210c2b8ddef85ab881fc0b9dd8b/run-090012-50379-3713cbc8de3647c7839595118a4b4be4.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```

## Command 3

```
rbox run . -- .venv/bin/python -m pytest -q tests/test_relay_first_ui.py tests/test_relay_page_ui.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=1s rsync=0s finish=0s Core=0s 总=2s
[rbox] sync(增量)：3152 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：22:02:53 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
........................                                                 [100%]
24 passed in 212.57s (0:03:32)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/853600311ba5cdd963ac175a365c417a/run-090240-55327-c89ab875620a4d6a89a8d0166a45e441.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
