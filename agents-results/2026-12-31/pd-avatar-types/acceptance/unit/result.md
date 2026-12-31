# Machine evidence

- Run ID: avatar-types-card
- Status: PASS
- Source identity: 9bfec9d539ac4f518ace6fd84291addb6c9c6283
- Layer: machine/unit

## Execution

Recorded at: 2026-12-31T19:03:10.271264+00:00

## Command 1

```
rbox run /Users/vsiyo/.local/share/task-worktrees/production-desk-avatar-types-1231 -- .venv/bin/python -m pytest -q tests/test_avatar_videoretalk.py tests/test_avatar_http_oss.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=1s 清单(git)=0s 清单(哈希)=1s compare=5s rsync=0s finish=1s Core=0s 总=8s
[rbox] sync(换路径打底)：3159 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 1.17s
Installed 40 packages in 44ms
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
[rbox] 排队 heavy：03:02:58 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
.................................                                        [100%]
33 passed in 8.70s
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/4275d9cdd999bf9d102f3f88b4144e54/run-140236-83218-d4455c54e2b34996a396f6b346e062f6.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
