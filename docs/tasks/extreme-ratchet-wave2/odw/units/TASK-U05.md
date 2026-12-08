<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U05 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/bridge/mac_openclaw_runner.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/bridge/migrate_content_os.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/bridge/openclaw_video_execution.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/bridge/process_openclaw_queue.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/apply_additions_merge.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/archive_project.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/ensure_project_structure.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/link_batch_to_content_project.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/plan_additions_merge.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/plan_inbox_batches.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/project_bootstrap.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/select_repeat_photo_groups.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_wave2_bridge_intake_atomic.py`（新建） | 本单元命中清单 | 迁移队列结果、项目归档、批次入库与素材结构记录 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_wave2_bridge_intake_atomic.py,test_mac_openclaw_runner.py,test_migrate_content_os_v2.py,test_openclaw_video_execution.py,test_openclaw_queue.py,test_queue_identity.py,test_archive_project.py,test_project_structure_v2.py,test_batch_content_link.py,test_plan_inbox_batches.py,test_media_common_io.py,test_asset_library_foundation.py,test_p2_photo_remaining.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U05.json scripts/bridge/mac_openclaw_runner.py scripts/bridge/migrate_content_os.py scripts/bridge/openclaw_video_execution.py scripts/bridge/process_openclaw_queue.py scripts/intake/apply_additions_merge.py scripts/intake/archive_project.py scripts/intake/ensure_project_structure.py scripts/intake/link_batch_to_content_project.py scripts/intake/plan_additions_merge.py scripts/intake/plan_inbox_batches.py scripts/intake/project_bootstrap.py scripts/intake/select_repeat_photo_groups.py tests/test_wave2_bridge_intake_atomic.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 队列、批次和归档记录在失效时保留先前完整文件，取消半份候选，记录名与协议不变，25 处命中归零。 |

- 目标层：small / medium

## 命中清单

25 处。下列路径与单元表中的绝对路径对应，编号后是起点行号。

- `scripts/bridge/mac_openclaw_runner.py` · `REL-23` `463`、`578`
- `scripts/bridge/migrate_content_os.py` · `REL-23` `122`
- `scripts/bridge/openclaw_video_execution.py` · `REL-23` `247`、`315`、`321`、`411`、`575`
- `scripts/bridge/process_openclaw_queue.py` · `REL-23` `415`、`435`
- `scripts/intake/apply_additions_merge.py` · `REL-23` `79`
- `scripts/intake/archive_project.py` · `REL-23` `159`、`186`
- `scripts/intake/ensure_project_structure.py` · `REL-23` `76`、`141`
- `scripts/intake/link_batch_to_content_project.py` · `REL-23` `208`
- `scripts/intake/plan_additions_merge.py` · `REL-23` `357`、`358`、`397`
- `scripts/intake/plan_inbox_batches.py` · `REL-23` `246`
- `scripts/intake/project_bootstrap.py` · `REL-23` `282`、`307`、`369`
- `scripts/intake/select_repeat_photo_groups.py` · `REL-23` `153`、`288`

## 实施要求

- 保持 Mac Runner 的队列标识、版本/编辑方式、生成收据和外部调用退出码。OpenClaw marker、候选 JSON、两份日志保持原有临时名、序列化及提交顺序，依照消费者检查写前后是否有读取或移动。
- 素材导入及归档保持原 mkdir、归档索引、回执和项目链接的顺序与内容；link_batch_to_content_project 的句柄写改成同目录暂存。确认迭代消费一轮，失败用夹具注入，核对旧内容和原错误。
- 桥接仅在临时 media/vault 上验证；不改云侧任务 YAML、真实 Obsidian 内容或原始素材。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_wave2_bridge_intake_atomic.py`
- 只读 `test_mac_openclaw_runner.py`、`test_migrate_content_os_v2.py`、`test_openclaw_video_execution.py`、`test_openclaw_queue.py`、`test_queue_identity.py`、`test_archive_project.py`、`test_project_structure_v2.py`、`test_batch_content_link.py`、`test_plan_inbox_batches.py`、`test_media_common_io.py`、`test_asset_library_foundation.py`、`test_p2_photo_remaining.py`

## 验收标准与完成条件

- 队列、批次和归档记录在失效时保留先前完整文件，取消半份候选，记录名与协议不变，25 处命中归零。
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
| REL-23 有顺序的记录写入 | 保留回执、标记和队列发布次序 | 先发布标记再写半份 JSON | 单元表 |
| TEST-04 回归数据 | 覆盖实际字段与失败分支，只用夹具 | 只构造一路成功 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
