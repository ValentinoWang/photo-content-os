<!-- drive-task-kind: unit -->

## 背景

用户 2026-12-31 手机要求：Mac 上的素材也走「AI 判图、发到手机、人改判、不断迭代」，固化成制作台的工作流。现在这条路只收照片图库。本单做单元 B：让一个 Mac 文件夹从取小图一直走到收回改判。方向见 `03-收敛稿.md`，每一处依赖照片库标识的位置见 `02-只读梳理.md` 第一、二节。单元 A、A2 已提交。

已定取舍：
1. 入口：`phone_desk.py run --folder <文件夹>`，可带 `--title <标题>`，不写就用文件夹名。不能和 `--since` 同用。不带 `--folder` 时行为和现在完全一样。一次只收一个文件夹，超过一批的张数就分批，和图库同一套分页。
2. 新文件 `scripts/intake/photos_folder.py` 提供 `scan_photo_folder`，扫描和算摘要直接调用现有的 `scan_media_manifest.scan_folder` 与 `media.file_sha256`，产出和 `scan_library` 同样形状的批次。批次加 `sourceKind`：图库 `icloud_photos`，文件夹 `local_folder`；旧批次没有时当作 `icloud_photos`。
3. 文件夹里每张的 `localIdentifier` 写 `folder:sha256:<64 位摘要>`，按原文件内容算。内容相同的多份只判一次，来源路径全记在本机批次里的 `sourcePaths`。路径只留在本机，不进手机包、不进回执、不进日志输出。
4. 收 jpg、jpeg、heic、png，递归子文件夹，跳过隐藏文件。符号链接、照片图库包（`.photoslibrary`）、读不出的文件不跟进；读不出的计数并写进结果，不当成没有。这一单不收视频。
5. 截屏不给模型看：文件名含「截屏」「截图」「Screenshot」「Screen Shot」的，或者 png 且没有相机型号的，按截屏处理，和图库里的截屏走同一条路。
6. 拍摄时间取照片里记的时间，没有就用文件修改时间并标明；分趟照旧按时间，文件夹来源整批算一趟，标题用 `--title`。
7. 原文件只读：不移动、不改名、不改内容、不删。判图前后各核一次摘要，变了就停。
8. 扫描进度、已看集合按来源分开存，文件夹的日期不许影响图库的补扫起点。同一张已经发过手机的不再发。
9. 相似的组：手机包里同组每张都带 `groupKey`，不只重复的那几张；不是重复的 `group` 仍写 `none`。图库来源也一样。组数和现在 `find_similarity_groups` 算的一致，不另写算法。
10. 收回改判：人工决定照常落盘，到排原片之前为止。文件夹来源不写相册、不取原片，回执写 `status=done`，两个相册字段、`cutExpectedCount` 写空，`originals` 写空列表。重复同步只产生一次结果，中断后能接着报。不许为了通过完成判断而伪造写相册成功。
11. `photos_triage.apply_batch` 遇到文件夹批次直接拒绝，错误码 `folder_batch_no_album`。
12. 不调真模型、不连真策划台、不碰真照片图库；测试用临时文件夹里画出来的假图和现有假命令。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| B | 新建 `scripts/intake/photos_folder.py`<br>`scripts/intake/photos_triage.py`<br>`scripts/intake/phone_desk.py`<br>`scripts/intake/phone_pack.py`<br>`scripts/intake/phone_transfer.py`<br>`scripts/intake/phone_sync.py`<br>`scripts/intake/phone_originals.py`<br>新建 `tests/test_photos_folder.py`<br>`tests/test_photos_triage.py`<br>`tests/test_phone_desk.py`<br>`tests/test_phone_pack.py`<br>`tests/test_phone_transfer.py`<br>`tests/test_phone_sync.py`<br>`tests/test_phone_originals.py`<br>`tests/test_phone_replay.py`<br>`scripts/README.md` | `02-只读梳理.md` 第一、二节列的位置 | 按「已定取舍」1 到 12 | `cd ~/.local/share/task-worktrees/production-desk-photo-judge-flow && env RBOX_ADAPTER=~/.local/share/task-worktrees/production-desk-photo-judge-flow/.agents/skills/photo-remote-dev-box/scripts/adapter.sh RBOX_HOST=auto RBOX_WORKLOAD=backend-test ~/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/remote-dev-box/scripts/rbox run ~/.local/share/task-worktrees/production-desk-photo-judge-flow -- .venv/bin/python -m pytest -q tests/test_photos_folder.py tests/test_photos_triage.py tests/test_photos_viewing.py tests/test_phone_desk.py tests/test_phone_pack.py tests/test_phone_transfer.py tests/test_phone_sync.py tests/test_phone_originals.py tests/test_phone_replay.py` | 命令退出码 0；新增用例覆盖：文件夹从扫描走到发送再收回改判的整条路、内容相同只判一次、截屏不给模型看、读不出的文件被计数、判图中途原文件变了就停、路径不出现在手机包和输出里、文件夹来源不写相册不排原片、重复同步只有一次结果、图库的补扫起点不受影响、相似但不重复的也带 `groupKey` |

- 目标层：large
- 改动前先跑一次记下基线；调试时可以单跑某一份，九份分开并行跑。
- 固定结果文件因 `groupKey` 变化要更新时，先逐条说明哪几张为什么变，再更新。
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 查重记录

- 新增依赖：无
- 新增公共函数：scan_photo_folder

记录：`reuse-check.md`

## 固定规则

- 工作区主人是派你的会话 03b33065-b818-4006-baa9-4b7c8b058299，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 读配置、凭据或外部数据出错时 | 区分确实缺失、不可读、降级、处理中和未知；读取成功且为空才报缺失，保留真实原因，只有用户能修的情况才给相应入口 | 违反 BE-11 | 见上方验证命令 |
| OPS-05 写 shell 脚本 | 删除式同步先取回核对独有产物，失败传退出码停远端执行。｜ tee 开 pipefail 或直写文件。set -e 下 git ad… | 违反 OPS-05 | 见上方验证命令 |
