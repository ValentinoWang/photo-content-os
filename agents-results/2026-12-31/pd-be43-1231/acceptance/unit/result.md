# Machine evidence

- Run ID: types-1231-handoff
- Status: PASS
- Source identity: 21d25e83f5f8981780e79443e43d3a9e2852561b
- Layer: machine/unit

## Execution

Recorded at: 2026-12-31T20:32:34.957520+00:00

## Command 1

```
rbox run /Users/vsiyo/.local/share/task-worktrees/production-desk-pd-be43-1231 -- .venv/bin/python -m pytest -q tests/test_import_direction.py tests/test_project_import_order.py tests/test_scripts_import_modes.py tests/test_archive_location_config.py tests/test_second_copy.py tests/test_work_facts.py tests/test_p2_project_store.py tests/test_archive_replica.py tests/test_media_common_io.py tests/test_p0_edl_contract.py tests/test_ssot_edl_bridge.py tests/test_speech_job.py tests/test_p3_transcription.py tests/test_transcript_to_srt.py tests/test_script_sheet.py tests/test_migrate_content_os_v2.py tests/test_asset_library_foundation.py tests/test_photo_viewers.py tests/test_enqueue_openclaw_queue_job.py tests/test_openclaw_video_execution.py tests/test_model_provider_config.py tests/test_onboarding_state.py tests/test_direct_job_schema_imports.py tests/test_review_capability_registry.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
文件不存在：/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/remote-dev-box/scripts/snapshot_index.py
rbox: 开发机 hed-584d0831ae5c-g1 远端命令退出码 3
[rbox] Core 技能已同步
文件不存在：/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/tools/console/atomic_io.py
rbox: 开发机 hed-584d0831ae5c-g1 远端命令退出码 3
[rbox] Core 外部依赖已同步
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=3s rsync=1s finish=1s Core=3s 总=9s
[rbox] sync(镜像底稿打底)：3174 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 1.39s
Installed 40 packages in 140ms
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
[rbox] 排队 heavy：04:31:08 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
................................................... [ 15%]
........................................................................ [ 38%]
......................................................... [ 56%]
........................................................................ [ 78%]
.....................................................................                            [100%]
321 passed, 84 subtests passed in 82.57s (0:01:22)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/5684952e122bc39287785bfa8ecda8d7/run-153042-90614-bb4b926b7c6e42cb879140219348308b.log
{
  "status": "idle",
  "exit_code": 0
}
```
