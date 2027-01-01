# Machine evidence

- Run ID: 20270101T131500Z-rbox-48b3a3
- Status: PASS
- Source identity: 48b3a35a1a0310066131b1ab016edd2987ef1fcf
- Layer: machine/unit

## Execution

Recorded at: 2027-01-01T13:09:54.567003+00:00

## Command 1

```
rbox run . -- bash -lc '.venv/bin/python --version; bash -n .agents/skills/photo-remote-dev-box/scripts/prep_remote.sh || exit 1; printf "%s\n" tests/test_settings_places_ui.py tests/test_concat_backend.py | xargs -P 2 -n 1 .venv/bin/python -m pytest -q -p no:cacheprovider'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
文件不存在：/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/remote-dev-box/scripts/snapshot_index.py
rbox: 开发机 hed-0efa90c63340-g1 远端命令退出码 3
[rbox] Core 技能已同步
文件不存在：/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/tools/console/atomic_io.py
rbox: 开发机 hed-0efa90c63340-g1 远端命令退出码 3
[rbox] Core 外部依赖已同步
[rbox] sync 耗时 准备=0s 清单(git)=1s 清单(哈希)=2s compare=3s rsync=6s finish=1s Core=5s 总=18s
[rbox] sync(镜像底稿打底)：3204 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 1.56s
Prepared 1 package in 13ms
Installed 40 packages in 121ms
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
[rbox] 排队 light：21:09:12 开始等
[rbox] 轮到了，排了 0 秒（槽位 1）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
Python 3.12.3
..............s............                                               [100%]
25 passed, 1 skipped in 9.71s
...                                                                     [100%]
4 passed in 31.41s
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/07855965c3611268c9ed20b97d5993e5/run-080633-13604-f407a4e464c54af59e738c0c2b3c54c2.log
{
  "status": "idle",
  "exit_code": 0
}
```
