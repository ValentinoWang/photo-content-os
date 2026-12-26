# Machine evidence

- Run ID: batch6-d0bdcb8
- Status: PASS
- Source identity: d0bdcb8b01d205c739b6ceb1525d81cc87d49595
- Layer: machine/unit

## Execution

Recorded at: 2026-12-26T00:31:13.940835+00:00

## Command 1

```
rbox run . -- .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_board_page_ui.py tests/test_concat_embed_probe.py tests/test_direct_page_ui.py tests/test_film_submit_ui.py tests/test_full_suite_schedule.py tests/test_home_page_ui.py tests/test_inbox_hub_ui.py tests/test_library_page_ui.py tests/test_mend_page_ui.py tests/test_plan_page_ui.py tests/test_repository_privacy.py tests/test_script_frame_ui.py tests/test_shots_page_ui.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=1s 清单(哈希)=2s compare=3s rsync=0s finish=2s Core=0s 总=8s
[rbox] sync(换路径打底)：2970 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: /usr/bin/python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 176ms
Installed 40 packages in 28ms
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
[rbox] 排队 heavy：08:24:11 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
........................................................................ [ 42%]
........................................................................ [ 84%]
..........................                    [100%]
170 passed, 27 subtests passed in 418.68s (0:06:58)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/454ebbc6a8c1b96040985489064b613d/run-082341-87215-5b3d7a81b6c14cf880a87d315d705666.log
{
  "status": "idle",
  "exit_code": 0
}
```
