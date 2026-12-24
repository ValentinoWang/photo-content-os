# Machine evidence

- Run ID: layer3-e634d58
- Status: PASS
- Source identity: e634d58c08daee50875946e69ed16e52f4ce7d9b
- Layer: machine/unit

## Execution

Recorded at: 2026-12-24T20:50:24.847128+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_archive_project.py tests/test_split_long_video.py tests/test_footage_tiers.py tests/test_media_trash_flow.py tests/test_media_migration_rollback.py tests/test_told_sentence.py tests/test_footage_naming.py tests/test_inbox_frame.py tests/test_desk_runtime.py tests/test_desk_approvals.py tests/test_desk_session_expiry.py tests/test_studio_home.py tests/test_music_library.py tests/test_content_os_doctor.py tests/test_p2_frontend_contract.py tests/test_desk_catalog.py tests/test_full_suite_schedule.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
文件不存在：/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/remote-dev-box/scripts/chrome_apparmor.sh
rbox: 开发机 hed-f433e62144d3-g1 远端命令退出码 3
[rbox] Core 技能已同步
文件不存在：/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/tools/console/atomic_io.py
rbox: 开发机 hed-f433e62144d3-g1 远端命令退出码 3
[rbox] Core 外部依赖已同步
[rbox] sync 耗时 准备=0s 清单(git)=3s 清单(哈希)=6s compare=5s rsync=32s finish=3s Core=7s 总=56s
[rbox] sync(换路径打底)：2763 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 160ms
Installed 40 packages in 24ms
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
[photo] Node 24.13.0 Playwright 1.61.1 Chromium 1228 (26s)
[photo] ffmpeg 9.1 HIT
ControlSocket /Users/vsiyo/.ssh/cm-4eef6b8b3f61e97ef9662bb166437d48d2dc83c5 already exists, disabling multiplexing
[rbox] 排队 heavy：04:48:28 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
......................................................s...................................................................................... [ 57%]
........................................................................ [ 86%]
..................................                                     [100%]
246 passed, 1 skipped, 5 subtests passed in 104.68s (0:01:44)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/e9411d6bb9de28f77f3cefe2dac35a4f/run-044630-86877-a011d8ba855d43a4b8dfd9d597492b19.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
