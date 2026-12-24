# Machine evidence

- Run ID: g02-babb4de
- Status: PASS
- Source identity: babb4dec0b8d32e5bafd16f0b3702a2f9e770768
- Layer: machine/unit

## Execution

Recorded at: 2026-12-24T03:41:24.279219+00:00

## Command 1

```
rbox run . -- .venv/bin/python -c 'from pathlib import Path
from hashlib import sha256
import yaml
ignore=Path(".gitignore").read_bytes()
adapter=Path(".harness/overlays/project-harness-adapter.yaml").read_bytes()
assert sha256(ignore).hexdigest()=="9221f022a12ed3d2885ade58d667c2a41a31a975b939a93c1607bd650755cc7a"
assert sha256(adapter).hexdigest()=="078ffee2f9b66d168ff4dc6cc1236bbf52c89236f64e2765682f95a5ac8ec68b"
rules=ignore.decode().splitlines()
assert "/acceptance/.delivery-check.json" in rules
for folder in ("recipe_samples","style_library"):
    assert rules.index("*.mp4") < rules.index("!scripts/direct_video/"+folder+"/**/*.mp4")
config=yaml.safe_load(adapter)
assert config["branches"]=={"integration":"dev","release":"main"}
assert {".gitignore",".harness/**","agents-results/lesson-trailer-log.jsonl","docs/design-drafts/_shared/**"} <= set(config["acceptance"]["machine_only_paths"])
print("babb4de: ignore and adapter SHA-256 matched, sample exceptions after *.mp4, dev/main and four machine paths verified")'
```

Execution target: rbox

Exit code: 0

```
[rbox] Core 技能已同步
文件不存在：[本机路径已隐去]/atomic_io.py
rbox: 开发机 [开发机编号已隐去] 远端命令退出码 3
[rbox] Core 外部依赖已同步
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
Using CPython 3.12.3 interpreter at: [系统解释器] python3
Creating virtual environment at: .venv
Activate with: source .venv/bin/activate
Resolved 40 packages in 497ms
Downloading hf-xet (4.2MiB)
Downloading pymediainfo (9.0MiB)
Downloading cryptography (4.3MiB)
Downloading pillow-heif (5.2MiB)
Downloading pycryptodomex (2.2MiB)
Downloading pillow (6.7MiB)
Downloading opencv-python-headless (51.5MiB)
Downloading numpy (15.8MiB)
Downloading pygments (1.2MiB)
 Downloading pillow-heif
 Downloading pygments
 Downloading cryptography
 Downloading pillow
 Downloading numpy
 Downloading pycryptodomex
 Downloading pymediainfo
 Downloading hf-xet
 Downloading opencv-python-headless
Prepared 40 packages in 3.68s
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
 + rpds-py==2026.9.1
 + scenedetect==0.6.7.1
 + tqdm==4.70.2
 + typing-extensions==4.16.0
 + urllib3==2.8.1
ffmpeg.xz: OK
ffmpeg version n9.1-55-g7b14643730-20261222 Copyright (c) 2000-2026 the FFmpeg developers
[rbox] 排队 heavy：11:40:24 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
[rbox] scope 不可用，保留槽位锁：Failed to start transient scope unit: Interactive authentication required.
babb4de: ignore and adapter SHA-256 matched, sample exceptions after *.mp4, dev/main and four machine paths verified
[rbox] 退出码 0，完整日志 [远端路径已隐去]
{
  "status": "released",
  "exit_code": 0
}
```
