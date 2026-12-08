<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U04 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/creative/review_output_video.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/pipeline/analysis_tiering.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/pipeline/select_shots.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/pipeline/write_content_summary.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/run_analyze_project.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_wave2_analysis_atomic_writes.py`（新建） | 本单元命中清单 | 迁移评审报告、批处理分析计划及摘要，完整发布 CSV 和文本 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_wave2_analysis_atomic_writes.py,test_output_video_review.py,test_pipeline_manifest_roundoff.py,test_p5c2_local_review_runner.py,test_p5_local_prompts.py,test_p0_llm_and_evidence.py,test_p3_tiering_preview.py,test_select_shots_r208.py,test_shot_selection_a2.py,test_p2_photo_remaining.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U04.json scripts/creative/review_output_video.py scripts/pipeline/analysis_tiering.py scripts/pipeline/select_shots.py scripts/pipeline/write_content_summary.py scripts/run_analyze_project.py tests/test_wave2_analysis_atomic_writes.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 评审 CSV 的方言和换行、分析与摘要的产物字节一致；失败不覆盖原文件，15 处命中归零。 |

- 目标层：small / medium

## 命中清单

15 处。下列路径与单元表中的绝对路径对应，编号后是起点行号。

- `scripts/creative/review_output_video.py` · `REL-23` `2179`、`2202`、`2216`、`2319`、`2455`、`2630`、`2648`、`2888`
- `scripts/pipeline/analysis_tiering.py` · `REL-23` `424`
- `scripts/pipeline/select_shots.py` · `REL-23` `484`、`599`
- `scripts/pipeline/write_content_summary.py` · `REL-23` `233`、`274`、`339`
- `scripts/run_analyze_project.py` · `REL-23` `73`

## 实施要求

- review_output_video 的 8 个写点分别保持 prompt、原始模型输出、JSON、Markdown 与 CSV 的原路径和输出顺序；CSV 按原 dialect、encoding 和 newline 走原子流写。模拟 writer/replace 失败核对旧文件仍完整。
- 选镜原始返回、HTML、项目摘要和分析计划保持字节格式、报错和创建目录时机。任务涉及命中处的本地持久化，使用测试替身跑模型/媒体输入；不要运行真实模型和项目目录。
- U03 正在收敛状态类型，本单元只改现有持久化调用，保留评审状态生产值与返回对象，现有评审调用方可以与 U03 独立验收。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_wave2_analysis_atomic_writes.py`
- 只读 `test_output_video_review.py`、`test_pipeline_manifest_roundoff.py`、`test_p5c2_local_review_runner.py`、`test_p5_local_prompts.py`、`test_p0_llm_and_evidence.py`、`test_p3_tiering_preview.py`、`test_select_shots_r208.py`、`test_shot_selection_a2.py`、`test_p2_photo_remaining.py`

## 验收标准与完成条件

- 评审 CSV 的方言和换行、分析与摘要的产物字节一致；失败不覆盖原文件，15 处命中归零。
- 前台执行表中命令，测试通过且范围命中 0。起点已有失败须附同环境及相同选择器的 f0209ef 复现和范围探针。
- 文件只改上表，使用合成夹具，不调付费接口、不跑本机测试、不 push。验证后只在子工作区提交一笔，交提交号、真实退出码、探针输出和异常取舍。

## 依赖

U02 的共享入口提交已合入本子工作区起点。按 [接口表](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md) 选用入口，禁止复制原子写实现。

## 查重记录

- 新增依赖：无
- 新增公共函数：无
记录：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| REL-23 产物发布 | 保持 CSV 换行和编码，故障保留旧文件 | 半份 CSV 覆盖旧文件 | 单元表 |
| TEST-04 回归数据 | 覆盖实际字段与失败分支，只用夹具 | 只构造一路成功 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
