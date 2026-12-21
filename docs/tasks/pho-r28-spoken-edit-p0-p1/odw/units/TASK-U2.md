<!-- drive-task-kind: unit -->

## 背景

你是一线 worker，只做 U2，不得再派活。仅在当前工作区改本单元文件。禁止更改真实媒体/其他人工作/Studio/剪映；不真跑、不调付费接口，不用云端。禁止把私人材料、用户主目录绝对路径、日志或任务文件提交。只用临时 ffmpeg 合成媒体。由子总控统一按单元验收提交，勿 git add/commit/push。按 photo-remote-dev-box 走开发机，同一工作区的 rbox 命令串行执行，日志保存在仓库外。门禁和全量由子总控统一跑。报告返回证据和真实退出码，附 worker-exit-json。

  1. 新建 `spoken_batch_roughcut.py` 提供「多段原片 + 书面稿 + 交付规格（目标时长、帧率、HDR、字幕模式）」统一粗剪入口，支持多 take 跨文件合并选优与脱稿低对齐率安全回退，复用 `concat_adapter.generate_from_edl` 输出多源无损 Concat 粗稿（终版导出前字幕与顶栏批注黄字保持独立轨不烧死）；
  2. 在 `spoken_edit.py` 增加可配置口水填充词候选检测（如「就是说、那么、一个、其实」等，按词级边界给候选提示，默认不做强制自动硬删）；
  3. 定义独立顶栏批注轨（overlay annotation track）数据结构并输出到无损交接/粗稿；
  4. 区分本机词级转写运行时未安装（如缺 `funasr`）与转写失败的明确错误码。

接口约定 U2 写标准 Concat EDL，U1 generate_from_edl 接口签名不变，读 edl.delivery_spec (fps 数字, hdr 布尔, color_transfer ffprobe 名, bit_depth 整数, target_duration_sec, subtitle_mode), edl.captions 和 edl.annotations 均为独立 [{start,end,text}] 秒，U1 负责在工程接入独立轨（顶栏黄字若 MCP 不支持须有独立可编辑旁挂与明确回执），U2 负责交接与候选。U3 提供 check_spoken_output(video_path, edl, delivery_spec) 返回字典，沿用 delivery_spec，使用标准 clips 含 source_file、source_start_sec、source_end_sec、timeline_start_sec、timeline_end_sec 和 time_range（U2 写齐），可选 words 词级源秒 start/end/text。禁止伪造成功。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U2 | `scripts/creative/spoken_edit.py`、`scripts/edit_backends/precut.py`、`新建 scripts/creative/spoken_batch_roughcut.py`、`新建 tests/test_spoken_batch_roughcut.py` | P0-1 多段口播粗剪到 Concat、填充词与顶栏批注轨（独立可并行） | 按背景编号逐项实现并验证离线失败分支 | `.agents/skills/photo-remote-dev-box/scripts/rbox run "$PWD" -- .venv/bin/python -m pytest -q tests/test_spoken_batch_roughcut.py tests/test_word_timing_and_spoken_edit.py tests/test_spoken_script_alignment.py` | 多段运行时合成口播（含口水词、重录、顶栏批注）能稳定产出无损粗稿与候选清单，既有 `spoken_edit` 测试全过。 |

- 目标层：medium
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。

## 查重记录

- 新增依赖：无
- 新增公共函数：spoken_batch_roughcut、detect_filler_candidates

记录：../reuse-check.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| TEST-01 选这一轮跑哪些测试 | 每单元跑新旧模块测试，收尾在开发机跑必需检查（含安全门禁与运行时合同） | 只跑新单测不回归既有测试 | 见上方验证命令 |
| BE-11 读配置、凭据或外部数据出错时 | 区分缺失、不可读、降级、处理中与未知；不支持 HDR/60fps/本地 ASR 时显式报错不静默降级 | 静默压成 30fps 或 8-bit SDR | U1/U2/U3 负例测试 |
| TEST-04 给预算测试或回归测试造数据 | 音视频夹具运行时用 `ffmpeg` 动态生成真实内容，不提交真实媒体或空文件 | 用空字节或塞入真实原片 | U1–U5 pytest + 安全门禁 |
| TEST-13 加测试、加门禁之前 | 新增测试提交尾注写 `Test-Atom` 和 `Test-Purpose`；不削弱已有安全基线 | 缺尾注被提交钩子拒 | `git show` 看尾注 |
| OPS-05 写 shell 脚本 | 同步与验证失败传播真实退出码并停止；重活统一走开发机 `rbox` | 本机硬跑重活或吞退出码 | 各单元 `rbox run` 退出码 |
| DEL-07 用了替身 | 汇报写明哪些用合成媒体、哪些用替身（本次不真跑、不调付费接口） | 未说明使用了替身与离线估算 | 汇报自查 |

## 固定规则

- 工作区主人是派你的会话 01a299ed-ba75-7a60-8e07-177c45313c4e，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
