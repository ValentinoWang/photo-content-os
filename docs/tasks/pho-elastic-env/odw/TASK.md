<!-- drive-task-kind: unit -->

## 背景

制作台的固定开发机已退租，现在只用临时机（HE 弹性池，登录用户 ubuntu）。项目适配只写了固定机的 `setup_remote.sh`，临时机上没有 `.venv`，自带 ffmpeg 6.1 也不支持代码用的 `-/filter_complex`，所以 `rbox run <目录> -- .venv/bin/python -m pytest …` 必失败。2026-12-22 用临时办法跑通过：uv 建 `.venv`，装 `requirements-dev.txt`（去掉 torch、torchvision、open_clip_torch、musicdl）加 `requests==2.34.2`，再放一份 ffmpeg 9.1，14 个测试文件 166 passed。`setup_remote.sh` 里 ffmpeg 9.0 的下载地址已 404，BtbN 现在只有 8.1 和 9.1。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| E1 | `.agents/skills/photo-remote-dev-box/scripts/adapter.sh`、`.agents/skills/photo-remote-dev-box/scripts/setup_remote.sh`、`.agents/skills/photo-remote-dev-box/scripts/prep_remote.sh`、`requirements-dev.txt` | 借到临时机、代码同步之后，执行命令之前 | (1) 临时机上自动准备好 `.venv`：优先沿用 HE Core 已有的依赖准备入口（`lease_workspace.sh` 的 workspace_dependencies、DEP_DIRS、prep_remote.sh），项目侧能解决就不改 Core；按 requirements-dev.txt 内容做指纹，同一台机没变就跳过；默认不装 torch 这类大包，用到时给出明确报错和开关；(2) `requests` 是直接 import 的依赖，写进 requirements-dev.txt，版本 2.34.2；(3) ffmpeg 用 9.1：本机缓存 `~/.local/share/photo-rbox/ffmpeg-n9.1-linux64.xz`（sha256 68ea9917df465ca979ab4a694f913ed0cf03cb405debb206cebfbb871b0ea295，55 MB）送到临时机的 `$RBOX_LOGDIR/bin/ffmpeg`，核对校验值，同一台机已有就跳过；缓存缺失或校验不符要报错并写明怎么补，不能悄悄用旧版；(4) setup_remote.sh 的失效地址改成现有的 9.1；(5) 准备失败必须以非零退出、不执行用户命令 | `cd /Users/vsiyo/.local/share/task-worktrees/production-desk-pho-elastic-env && /Users/vsiyo/.local/share/task-worktrees/production-desk-pho-elastic-env/.agents/skills/photo-remote-dev-box/scripts/rbox run /Users/vsiyo/.local/share/task-worktrees/production-desk-pho-elastic-env -- .venv/bin/python -m pytest -q tests/test_spoken_hdr_fps_roundtrip.py tests/test_concat_backend.py tests/test_video_subtitle_wrapping.py tests/test_avatar_videoretalk.py tests/test_avatar_http_oss.py` | 不带任何额外准备，上面这条普通命令在临时机上全过；同一台机第二次准备会跳过；缓存校验不符时命令不执行且退出码非零 |

- 目标层：medium
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。

## 查重记录

- 新增依赖：requests
- 新增公共函数：无

记录：docs/tasks/pho-elastic-env/odw/reuse-notes.md

## 固定规则

- 工作区主人是派你的会话 e51f7886-3632-4aa6-a42a-ad2640b5cbe3，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。

## 规则卡短表

- OPS-05：准备、同步失败要传出真实退出码并停止远端执行。
- BE-11：缓存缺失、校验不符、下载失败要分开报，不能当成已就绪。
- OPS-13：本机不跑测试，只用 rbox 在开发机跑。

## 边界

- 不改业务代码和现有测试，不改 HE 仓库；若确认必须改 Core 才能做，停下写明原因和最小改法。
- 不改 `~/.config/harness/` 下的机器配置；需要改就写进汇报。
- 不提交、不推送，改动留在工作区由总控验收。
- 临时机返回 75 是排队，按提示同号续排；申请失败最多重试 2 次；不为省时间绕过检查。
- 遇到 spot_approval_required 就停下汇报，不自行放行费用。
