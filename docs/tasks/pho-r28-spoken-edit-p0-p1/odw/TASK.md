<!-- drive-task-kind: full -->

# Pho_R28 制作台口播粗剪 P0–P1 改造、过程数据双层沉淀与数字人测试

需求卡：`2026-12-21-Pho_R28-spoken-edit-p0-p1-and-avatar`（用户原话：「P0-P1 全部改动 同时测试数字人 开一个cdx 1 6.3A做为子总控使用odw尽量并行推进。」）

验收标准（原样抄录，不得删改）：
- **H-01**：查看多段口播粗剪与 Concat 导出回归测试报告；核对 60 帧输入在工程创建与读取往返中的帧率、高动态范围与独立字幕轨表现 → 多段原片与稿子能生成含填充词候选的无损粗稿工程，60 帧不再被强制锁成 30 帧，高动态范围与字幕轨边界有明确校验。
- **H-02**：运行跨剪点防错与成片验收的自动化合成音视频回归测试；核对累计倍速超限、短间隔碎切、色彩降级与局部音画偏移四类故障的检出结果 → 四类人工制造的合成故障均能稳定检出，且阈值按任务规格可配置、非全局写死。
- **H-03**：检查内部版本账本撤销记录与仓库安全门禁运行输出；核对本机私有过程案例清单与数字人离线测试及干跑费用估算结果 → 版本账本可追溯并局部撤销而对外仅露当前交付版，仓库安全门禁全绿无私人媒体和本机路径泄漏，数字人离线单测全过并输出准确干跑费用。

## 背景

依据 2026-12-21 跨模型讨论定稿（主仓库 `docs/discussions/2026-12-21-cadenvo-spoken-edit-postmortem/synthesis.md`）与同目录 `UNIT-BLUEPRINT.md`、`reuse-check.md`，由 `cdx 1` `gpt-6.3-astra` 作为二层子总控，使用 ODW 把 U1–U5 五个互不重叠的单元并行派发给一线执行方推进，逐项验收、联调并在收尾前新开只读线程盲审。

## 不要动

- 不改任何真实原片、美颜视频或仓库外创作项目文件；不改 `studio/**`、不恢复 `scripts/legacy_jianying/**`。
- **付费红线**：本次**不真跑、不调付费接口**，数字人仅跑离线单测与离线干跑估算，不向云端发送计费请求。
- **隐私红线**：严禁将真实音视频、截图、原始会话日志、实名稿件或本机绝对路径提交进 Git；测试夹具全部用 `ffmpeg` 运行时动态合成。
- 不推 `origin/main`，仅在当前任务工作区提交；所有 pytest 与门禁通过开发机 `rbox` 执行。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| M1 子总控 ODW 并行编排与收口 | `scripts/edit_backends/constants.py`、`scripts/edit_backends/editors/concat_adapter.py`、`scripts/video_tools/video_subtitles.py`、`scripts/creative/spoken_edit.py`、`scripts/edit_backends/precut.py`、`新建 scripts/creative/spoken_batch_roughcut.py`、`scripts/creative/review_output_video.py`、`scripts/check_repository_safety.py`、`新建 schemas/spoken-edit-benchmark.schema.json`、`新建 scripts/creative/delivery_ledger.py`、`scripts/avatar/videoretalk.py`、`scripts/video_tools/generate_avatar_clip.py`、`新建 tests/test_spoken_hdr_fps_roundtrip.py`、`新建 tests/test_spoken_batch_roughcut.py`、`新建 tests/test_spoken_output_qa.py`、`新建 tests/test_delivery_ledger.py` | 按 `UNIT-BLUEPRINT.md` 拆为 U1–U5 五个独立并行子单元 | 作为二层子总控（禁止再派子总控），按 `docs/tasks/pho-r28-spoken-edit-p0-p1/odw/UNIT-BLUEPRINT.md` 使用 ODW（`units.py` / `dispatch.py split-check` + `fanout`）把 U1–U5 并行派发给一线执行方推进，逐单元在开发机验收并分笔提交，最后统一联调并新开只读线程完成 `odw.py review` 盲审。 | `.agents/skills/photo-remote-dev-box/scripts/rbox run "$PWD" -- .venv/bin/python -m pytest -q tests/test_spoken_hdr_fps_roundtrip.py tests/test_spoken_batch_roughcut.py tests/test_spoken_output_qa.py tests/test_delivery_ledger.py tests/test_avatar_videoretalk.py tests/test_avatar_http_oss.py tests/test_repository_safety.py tests/test_repository_privacy.py` | U1–U5 全部开发机验收退出码 0、`check_repository_safety.py --base origin/main` 全绿、完成只读盲审并更新交接段 |

- 目标层：medium
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。

## 查重记录

- 新增依赖：无
- 新增公共函数：`spoken_batch_roughcut`、`detect_filler_candidates`、口播跨剪点与同步 QA 检查、`delivery_ledger`

记录：reuse-check.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| TEST-01 选这一轮跑哪些测试 | 每单元跑新旧模块测试，收尾在开发机跑必需检查（含安全门禁与运行时合同） | 只跑新单测不回归既有测试 | 见上方验证命令 |
| BE-11 读配置、凭据或外部数据出错时 | 区分缺失、不可读、降级、处理中与未知；不支持 HDR/60fps/本地 ASR 时显式报错不静默降级 | 静默压成 30fps 或 8-bit SDR | U1/U2/U3 负例测试 |
| TEST-04 给预算测试或回归测试造数据 | 音视频夹具运行时用 `ffmpeg` 动态生成真实内容，不提交真实媒体或空文件 | 用空字节或塞入真实原片 | U1–U5 pytest + 安全门禁 |
| TEST-13 加测试、加门禁之前 | 新增测试提交尾注写 `Test-Atom` 和 `Test-Purpose`；不削弱已有安全基线 | 缺尾注被提交钩子拒 | `git show` 看尾注 |
| OPS-05 写 shell 脚本 | 同步与验证失败传播真实退出码并停止；重活统一走开发机 `rbox` | 本机硬跑重活或吞退出码 | 各单元 `rbox run` 退出码 |
| DEL-07 用了替身 | 汇报写明哪些用合成媒体、哪些用替身（本次不真跑、不调付费接口） | 未说明使用了替身与离线估算 | 汇报自查 |

## 取舍裁定

- 你是父总控 `051b01a8-77fb-4c10-8b27-4084e370afc5` 派出的二层子总控（`role=sub-orchestrator`），禁止再派子总控；请使用 ODW 尽量并行派发 U1–U5 一线 worker，并在收尾前完成新线程盲审。
- 所有 QA 阈值通过任务规格配置，不把 74 秒 / 1.2 倍 / 0.15 秒写死成不可覆盖常量。
- 按单元清晰提交，尾注带 `Request: 2026-12-21-Pho_R28-spoken-edit-p0-p1-and-avatar`、`Verify: 2026-12-21-Pho_R28-spoken-edit-p0-p1-and-avatar/H-01..03` 及新测试的 `Test-Atom`/`Test-Purpose`。

## 固定规则

- 工作区主人是派你的会话 051b01a8-77fb-4c10-8b27-4084e370afc5，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。

## 交接

### 分单验收

- U1 · 01a299f0-d006-71d1-8b40-188c73c763f4 · e9016c5ee4 · 开发机 38 passed, 56 subtests passed in 18.68s，退出码 0。保留源帧率，核验 HDR 导出和独立字幕轨。
- U2 · 01a299f0-d008-7d13-86a2-87d17cb9e39d · 4b854f26f8 · 开发机 56 passed, 34 subtests passed in 2.42s，退出码 0。多源口播选段与逐词填充候选交接。
- U3 · 01a299f0-d007-71a3-ad16-f9186876e568 · 6a136c6f8f · 开发机 30 passed, 21 subtests passed in 17.53s，退出码 0。核算跨剪点风险与音画延迟并保护基准目录。
- U4 · 01a299f0-d007-7c50-a921-e81beb074995 · 789b3e1d2b · 开发机 3 passed in 0.09s，退出码 0。追加操作账本，按层撤销并只展示当前交付。
- U5 · 01a299f0-d00a-7b10-8c89-cb58c78b547e · e08e4aaadd · 开发机 32 passed in 10.69s，退出码 0。离线估算跳过凭据并拒绝错配的媒体流。

### 联调与盲审

- 基线为 `origin/main` 的 `856a683`。五个单元首次联调至 `e9016c5`，开发机 16 个关联测试文件共 170 项通过，另有 111 项子测试通过。运行时合同通过。
- 安装态测试使用已核对 SHA-256 的 wheel。外层 pytest 通过 `-o "pythonpath=$P1A_AGENT_WHEEL"` 导入，内层虚拟环境独立安装并核对文件来源。基线和本轮均复现了空时间线导致的回传失败。只读快照为空且时长为零时，先查工程锁，再打开已保存工程复核。重读仍空则中止。
- 开发机上的 x265 夹具显式写入 HEVC 色彩信息，模拟 SDR 降级时同步改掉继承的 PQ 帧标签。无标签的 10 位视频仍报错。
- 账号 1 只读盲审线程 `01a29a00-f09a-7760-8624-adcb77446128` 审阅 `856a683..e9016c5` 一轮。为固定订阅账号，通过 ODW 的 `dispatch.py start --intent review --account 1` 启动。静态意见由子总控裁定，未启动第二轮。

### 替总控定的

- 稿件对齐率默认下限为 80%，低于下限保留原片。填充词只提示，目标时长只记录偏差，避免为满足时长删掉口播。
- 根据 U1、U2 的接口约定，编辑器无法创建顶栏黄字轨时保留可编辑的独立批注文件，回执写明原因。旁挂批注需要人工处理，自动导出禁止无提示跳过。
- 同步核验分别测量音频、画面相对源片的偏移，再计算二者之差。对静止或无法可靠匹配的画面保留不确定状态。
- 数字人按首条实际选用的音轨分段并估价。离线干跑中 2.34 秒音频分为 1、1、0.34 秒，预计 0.19 元，未发起计费请求。
- 私有清单留在仓库外。沿用已核验的 114 个 SHA-256，另有 22 个旧版本标记缺失。74 秒的两种色彩版本共用一条交付偏好记录。

### 验证边界

媒体由 FFmpeg 临时合成，词级转写使用夹具，Concat MCP 和数字人 HTTP 服务使用替身。没有调用真实模型、真实编辑器或付费接口。机器验证不代替人工验收，不推送或合并。

### 盲审修复与最终结果

| 验收项 | 提交 | 回归证据 |
| --- | --- | --- |
| H-01 | `7d8d62a` | 主视频轨按轨道标识读回，每段保留源文件和独立时钟。两段主素材均进入导出清单，旁挂批注阻止自动导出。 |
| H-02 | `c7dc5f1` | 125 fps 中段只把画面延迟两帧，检出 16 ms 偏移。改为 17 ms 容差后通过。SDR 对照样本显式抽帧，避免转帧时改变源时钟。 |
| H-03 | `671f25f` | 混合容器内画面 10 秒、音轨 2 秒，干跑结果为 2 秒、0.16 元。 |

- A 级，开发机断网联调最终 173 项通过，另有 111 项子测试通过，退出码 0。下列命令在开发机已配置 wheel 和校验值的环境中执行。未复跑已交付的私有清单生成操作。
- **仓库安全门禁未通过，退出码 1。** 以原始 `856a683` 和原版检查器独立复核，每个快照已存在 309 个未登记媒体文件、26 个含本机路径的文件。逐笔核对媒体 SHA-256、违规行散列及计数，基线有 72 条不同的路径行记录。此次未新增违规，未修改白名单或存量路径清单。全仓结果不能记作通过。
- 补充检查中，音乐注册表和两项 CLI 帮助通过。大纲检查因缺少 `pipeline.extract_audio.sh` 退出 1，文档同步因 `obsidian_root` 局部变量未初始化退出 1。
- 在 `e9016c5` 上运行全仓 pytest，2004 项通过，56 项跳过，63 项失败。对相同的 63 项在干净基线复跑，均失败。依赖 Git 索引的导入检查另用带原始索引的基线复核。盲审修复后复跑上述 16 个关联文件，未再跑全仓。没有代签人工验收。

```bash
.venv/bin/python -m pytest -o "pythonpath=$P1A_AGENT_WHEEL" -q \
  tests/test_spoken_hdr_fps_roundtrip.py tests/test_p1a_installed_concat_return.py \
  tests/test_concat_backend.py tests/test_video_subtitle_wrapping.py \
  tests/test_concat_studio_alignment.py tests/test_concat_return.py tests/test_concat_real_selfie.py \
  tests/test_spoken_batch_roughcut.py tests/test_word_timing_and_spoken_edit.py tests/test_spoken_script_alignment.py \
  tests/test_spoken_output_qa.py tests/test_delivery_ledger.py tests/test_avatar_videoretalk.py \
  tests/test_avatar_http_oss.py tests/test_repository_safety.py tests/test_repository_privacy.py
bash scripts/check_runtime_contract.sh
.venv/bin/python scripts/check_repository_safety.py --base origin/main
```
