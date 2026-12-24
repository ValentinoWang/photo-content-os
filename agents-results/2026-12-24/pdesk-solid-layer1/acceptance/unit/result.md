# Machine evidence

- Run ID: layer1-34a4ff9
- Status: PASS
- Source identity: 34a4ff967bbdcb93b3b32f75268db9194747632c
- Layer: machine/unit

## Execution

Recorded at: 2026-12-24T10:40:55.101235+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_desk_approvals.py tests/test_desktop_openapi_route_sync.py tests/test_backend_hotspots_studio_transport.py tests/test_media_manifest_contract.py tests/test_scripts_import_modes.py tests/test_backend_hotspots_direct_dispatch.py tests/test_backend_hotspots_shot_selection.py tests/test_r278_style_base.py tests/test_r226_jobs.py tests/test_r226_api.py tests/test_r226_store.py
```

Execution target: rbox

Exit code: 0

```
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 487ms
Downloading pymediainfo (9.0MiB)
Downloading hf-xet (4.2MiB)
Downloading pillow-heif (5.2MiB)
Downloading cryptography (4.3MiB)
Downloading pycryptodomex (2.2MiB)
Downloading pygments (1.2MiB)
Downloading numpy (15.8MiB)
Downloading pillow (6.7MiB)
Downloading opencv-python-headless (51.5MiB)
 Downloading hf-xet
 Downloading pillow-heif
 Downloading cryptography
 Downloading pygments
 Downloading pymediainfo
 Downloading pycryptodomex
 Downloading pillow
 Downloading numpy
 Downloading opencv-python-headless
Prepared 40 packages in 5.24s
Installed 40 packages in 62ms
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
ffmpeg.xz: OK
ffmpeg version n9.1-55-g7b14643730-20261222 Copyright (c) 2000-2026 the FFmpeg developers
ControlSocket /Users/vsiyo/.ssh/cm-5bd188ad8c561120ee1e6fd20e0c0c325ae477ec already exists, disabling multiplexing
[rbox] 排队 heavy：18:37:23 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
.................................................................... [ 25%]
........................................................................ [ 51%]
........................................................................ [ 77%]
............................................................             [100%]
272 passed, 4 subtests passed in 208.54s (0:03:28)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/c3230dc08038d717696ac6b78f11080f/run-183402-13106-43de56efe7df4a2d983a92a94c2a7e3c.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
