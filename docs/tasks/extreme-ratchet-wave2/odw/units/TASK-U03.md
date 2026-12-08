<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U03 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/bridge/schemas.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/creative/schemas.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/creative/generate_ai_edit_log.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/creative/generate_storyboard_edl.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/creative/generate_ai_prompt.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/creative/match_materials_to_brief.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/creative/render_preview.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_creative_state_literals.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_wave2_creative_read_errors.py`（新建） | 本单元命中清单 | 落实闭合状态值、保留转发入口兼容、分辨缺图与读失败并改原子写 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_creative_state_literals.py,test_wave2_creative_read_errors.py,test_upstream_identity.py,test_upstream_session.py,test_media_manifest_contract.py,test_ai_edit_log.py,test_llm_creative_scripts.py,test_p5_local_prompts.py,test_material_match_report_contract.py,test_p0_storyboard_contract.py,test_p3_tiering_preview.py,test_r227_preview.py,test_output_video_review.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U03.json scripts/bridge/schemas.py scripts/creative/schemas.py scripts/creative/generate_ai_edit_log.py scripts/creative/generate_storyboard_edl.py scripts/creative/generate_ai_prompt.py scripts/creative/match_materials_to_brief.py scripts/creative/render_preview.py tests/test_creative_state_literals.py tests/test_wave2_creative_read_errors.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 7 处状态保留各自实际字面值与字段可空性，缺图与读失败可分辨，两处转发闭包完整，三类输出行为原样且全部 23 处归零。 |

- 目标层：small / medium

## 命中清单

23 处。下列路径与单元表中的绝对路径对应，编号后是起点行号。

- `scripts/bridge/schemas.py` · `ARCH-13` `10`
- `scripts/creative/schemas.py` · `ARCH-13` `156`、`660`、`661`、`676`、`743`、`744`
- `scripts/creative/generate_ai_edit_log.py` · `ARCH-15` `71`；`REL-23` `217`、`226`
- `scripts/creative/generate_storyboard_edl.py` · `ARCH-15` `67`；`REL-23` `240`、`244`
- `scripts/creative/generate_ai_prompt.py` · `REL-21` `64`、`69`；`REL-23` `261`、`318`、`327`、`332`、`336`
- `scripts/creative/match_materials_to_brief.py` · `REL-23` `193`、`196`
- `scripts/creative/render_preview.py` · `REL-23` `247`

## 实施要求

- 按作用域查生产、历史样本、消费者与前端实际字面值。配对已见 paired/rejected/unavailable；Live Photo 已见 complete_heic_mov_xmp、heic_mov_missing_xmp 及 None；分版本评审、紧凑评审和外层结果分别查证 success/partial/blocked、pass/warning/fail/unknown 各自适用范围，保留当前可缺和可空的差异。外部 ASR/音乐同名厂商 task_status 与本地评审分开。
- 两个 parse_frontmatter 在删前定向查全仓调用闭包。若有按名消费者保留模块级别名，已有参数名 text 与底层匹配；其余可直接调用共享实现。
- average_hash 的 Pillow 导入和图像读取分别处理。缺图维持无哈希，损坏/无权/依赖异常应保留可查的失败原因并由原 CLI 失败边界处理；不允许将损坏图当成没有图。测试用合成图和异常替身。其余写入复用 U02，严守既有去除旧 prompt、生成时序、内容和换行。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_creative_state_literals.py`、`test_wave2_creative_read_errors.py`
- 只读 `test_upstream_identity.py`、`test_upstream_session.py`、`test_media_manifest_contract.py`、`test_ai_edit_log.py`、`test_llm_creative_scripts.py`、`test_p5_local_prompts.py`、`test_material_match_report_contract.py`、`test_p0_storyboard_contract.py`、`test_p3_tiering_preview.py`、`test_r227_preview.py`、`test_output_video_review.py`

## 验收标准与完成条件

- 7 处状态保留各自实际字面值与字段可空性，缺图与读失败可分辨，两处转发闭包完整，三类输出行为原样且全部 23 处归零。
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
| BE-11 读失败 | 缺图可空，损坏和权限异常留原因 | 异常被吞成无哈希 | 单元表 |
| DEL-25 删除前查调用闭包 | 保留已支持别名与关键字签名 | 遗漏动态引用或测试替身 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
