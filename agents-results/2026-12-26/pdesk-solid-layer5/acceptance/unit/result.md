# Machine evidence

- Run ID: layer5-3f05277
- Status: PASS
- Source identity: 3f05277353cad2d19e616d0fbc87487bc388c84d
- Layer: machine/unit

## Execution

Recorded at: 2026-12-25T23:37:50.577850+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_inbox_walkthrough.py tests/test_take_assets.py tests/test_work_copies.py tests/test_archive_rename.py tests/test_media_processing_history.py tests/test_fetch_asset.py tests/test_speech_job.py tests/test_cut_plan_api.py tests/test_refine_session.py tests/test_export_ticket.py tests/test_desk_sheet.py tests/test_script_flow.py tests/test_projects_page_ui.py tests/test_home_page_ui.py tests/test_shots_page_ui.py tests/test_mend_page_ui.py tests/test_edit_page_ui.py tests/test_library_page_ui.py tests/test_files_page_ui.py tests/test_boot_with_broken_data.py tests/test_page_class_names.py tests/test_desk_approvals.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] Core 技能内容未变，跳过传输
[rbox] Core 外部依赖内容未变，跳过传输
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=2s compare=2s rsync=3s finish=1s Core=2s 总=10s
[rbox] sync(镜像底稿打底)：2969 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 167ms
Installed 40 packages in 74ms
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
[rbox] 排队 heavy：07:27:04 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
................................................................ [ 21%]
...................................................................... [ 46%]
........................................................................ [ 70%]
........................................................................ [ 95%]
.............                                                            [100%]
291 passed, 10 subtests passed in 625.62s (0:10:25)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/840b8e5cadf884c648a3e16f691aec5e/run-072632-96193-b1f4eb7edf514aa89b4a508212e3ec3f.log
{
  "status": "released",
  "exit_code": 0
}
```
