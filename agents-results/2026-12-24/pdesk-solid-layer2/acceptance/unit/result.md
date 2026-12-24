# Machine evidence

- Run ID: layer2-ea1736b
- Status: PASS
- Source identity: ea1736ba2d2e95f5a06da41e5d363fd7f320864f
- Layer: machine/unit

## Execution

Recorded at: 2026-12-24T12:05:25.090190+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_concat_backend.py tests/test_desk_approvals.py tests/test_desk_cli.py tests/test_edit_handoff_pack.py tests/test_full_checklist_acceptance.py tests/test_media_layout_migration.py tests/test_media_reference_rewrite.py tests/test_openclaw_video_execution.py tests/test_p2_frontend_contract.py tests/test_p2_desktop_server.py tests/test_full_suite_schedule.py
```

Execution target: rbox

Exit code: 0

```
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 514ms
Downloading pymediainfo (9.0MiB)
Downloading hf-xet (4.2MiB)
Downloading pycryptodomex (2.2MiB)
Downloading opencv-python-headless (51.5MiB)
Downloading numpy (15.8MiB)
Downloading pillow-heif (5.2MiB)
Downloading cryptography (4.3MiB)
Downloading pillow (6.7MiB)
Downloading pygments (1.2MiB)
 Downloading hf-xet
 Downloading pygments
 Downloading pymediainfo
 Downloading pycryptodomex
 Downloading pillow
 Downloading numpy
 Downloading cryptography
 Downloading pillow-heif
 Downloading opencv-python-headless
Prepared 40 packages in 6.95s
Installed 40 packages in 27ms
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
 + rpds-py==2026.9.1
 + scenedetect==0.6.7.1
 + tqdm==4.70.2
 + typing-extensions==4.16.0
 + urllib3==2.8.1
[photo] Node 24.13.0 Playwright 1.61.1 Chromium 1228 (35s)
ffmpeg.xz: OK
ffmpeg version n9.1-55-g7b14643730-20261222 Copyright (c) 2000-2026 the FFmpeg developers
[rbox] 排队 heavy：20:04:31 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
............................................................. [ 60%]
........................................                  [100%]
101 passed, 26 subtests passed in 19.55s
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/8ae1d03fac45655be7325135130d35cb/run-200049-26823-0db61168b7d7428ebb175022f72d4a8e.log
TX unavailable, retaining upper bound: TimeoutExpired
{
  "status": "released",
  "exit_code": 0
}
```
