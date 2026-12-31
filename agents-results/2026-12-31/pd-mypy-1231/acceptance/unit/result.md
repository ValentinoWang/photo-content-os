# Machine evidence

- Run ID: mypy-1231-regression
- Status: PASS
- Source identity: e212e7ed4503e7485fa6c91ccf3c8d2e641c8413
- Layer: machine/unit

## Execution

Recorded at: 2026-12-31T20:47:36.540223+00:00

## Command 1

```
rbox run /Users/vsiyo/.local/share/task-worktrees/production-desk-pd-mypy-1231 -- .venv/bin/python -m pytest -q tests/test_import_direction.py tests/test_project_import_order.py tests/test_scripts_import_modes.py tests/test_archive_location_config.py tests/test_second_copy.py tests/test_work_facts.py tests/test_p2_project_store.py tests/test_archive_replica.py tests/test_media_common_io.py tests/test_p0_edl_contract.py tests/test_ssot_edl_bridge.py tests/test_speech_job.py tests/test_p3_transcription.py tests/test_transcript_to_srt.py tests/test_script_sheet.py tests/test_migrate_content_os_v2.py tests/test_asset_library_foundation.py tests/test_photo_viewers.py tests/test_enqueue_openclaw_queue_job.py tests/test_openclaw_video_execution.py tests/test_model_provider_config.py tests/test_onboarding_state.py tests/test_direct_job_schema_imports.py tests/test_review_capability_registry.py tests/test_r226_funasr_words.py tests/test_asset_library_api.py tests/test_footage_models.py::test_active_model_store_and_corruption_fail_closed tests/test_word_timing_and_spoken_edit.py tests/test_full_checklist_acceptance.py tests/test_desktop_openapi_route_sync.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=4s rsync=0s finish=1s Core=0s 总=6s
[rbox] sync(换路径打底)：3174 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 168ms
Installed 40 packages in 26ms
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
[rbox] 排队 heavy：04:45:42 开始等
[rbox] 轮到了，排了 0 秒（槽位 5,6,7,8）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
................................................... [ 12%]
........................................................................ [ 30%]
......................................................... [ 44%]
........................................................................ [ 62%]
................................................................................................ [ 85%]
........................................ [ 95%]
.................                                                        [100%]
405 passed, 116 subtests passed in 110.84s (0:01:50)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/d0030f6fcc603f2301961e72de09cdd7/run-154525-58832-2d3e84e165044b9a9a8c159c0c78143b.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
