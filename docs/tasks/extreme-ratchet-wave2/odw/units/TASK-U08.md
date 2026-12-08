<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U08 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/legacy_jianying/jianying_roughcut.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/media_ops/media_trash_flow.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/legacy_jianying/create_jianying_roughcut_draft.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/legacy_jianying/create_native_import_pack.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/legacy_jianying/generate_jianying_import_readme.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/legacy_jianying/probe_jianying_environment.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/legacy_jianying/validate_jianying_draft.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/legacy_jianying/validate_native_import_pack.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/media_ops/distribute_group_photos_by_name.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/media_ops/rename_media_file.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/media_ops/validate_media_decisions.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_wave2_media_trash_read_errors.py`（新建） | 本单元命中清单 | 区分素材读失败，迁移素材回执和历史写点到原子发布 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_wave2_media_trash_read_errors.py,test_media_trash_flow.py,test_media_common_io.py,test_asset_library_foundation.py,test_jianying_draft_plan.py,test_jianying_native_import_package.py,test_jianying_probe_paths.py,test_p5b_storyboard_contracts.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U08.json scripts/legacy_jianying/jianying_roughcut.py scripts/media_ops/media_trash_flow.py scripts/legacy_jianying/create_jianying_roughcut_draft.py scripts/legacy_jianying/create_native_import_pack.py scripts/legacy_jianying/generate_jianying_import_readme.py scripts/legacy_jianying/probe_jianying_environment.py scripts/legacy_jianying/validate_jianying_draft.py scripts/legacy_jianying/validate_native_import_pack.py scripts/media_ops/distribute_group_photos_by_name.py scripts/media_ops/rename_media_file.py scripts/media_ops/validate_media_decisions.py tests/test_wave2_media_trash_read_errors.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 读故障和验证失败可在诊断中区分，历史命中只做最低兼容改动，测试无真实素材或草稿，22 处命中归零。 |

- 目标层：small / medium

## 命中清单

22 处。下列路径与单元表中的绝对路径对应，编号后是起点行号。

- `scripts/legacy_jianying/jianying_roughcut.py` · `ARCH-15` `165`；`REL-23` `61`
- `scripts/media_ops/media_trash_flow.py` · `REL-21` `630`、`756`、`768`
- `scripts/legacy_jianying/create_jianying_roughcut_draft.py` · `REL-23` `89`、`186`、`235`
- `scripts/legacy_jianying/create_native_import_pack.py` · `REL-23` `233`、`258`、`264`、`340`
- `scripts/legacy_jianying/generate_jianying_import_readme.py` · `REL-23` `87`
- `scripts/legacy_jianying/probe_jianying_environment.py` · `REL-23` `152`
- `scripts/legacy_jianying/validate_jianying_draft.py` · `REL-23` `242`
- `scripts/legacy_jianying/validate_native_import_pack.py` · `REL-23` `221`
- `scripts/media_ops/distribute_group_photos_by_name.py` · `REL-23` `123`、`125`、`155`
- `scripts/media_ops/rename_media_file.py` · `REL-23` `319`、`342`
- `scripts/media_ops/validate_media_decisions.py` · `REL-23` `106`

## 实施要求

- 按已有异常或涵盖插件边界的明确失败处理，直接记录回收站 backend verify 两处故障及哈希读取故障，保留原 pending 结构、结果码和 location_id。测试真实为 false、文件缺失、读取异常、哈希值不同及成功分支，核对未误标完成或改原文件。
- 分组发放模板/说明、重命名日志与验证报告采用原子写且逐字保持输出。历史剪映仅按总控 D2 对 13 处命中做最低变更，保留已有校验、模板和证据；所有验证都用临时生成的夹具，实际草稿禁止读写。
- is_raw360_media 先查全仓按公开名字导入、关键字 path 和 monkeypatch，再选择直接别名或内联，保留准确判断与历史调用行为。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_wave2_media_trash_read_errors.py`
- 只读 `test_media_trash_flow.py`、`test_media_common_io.py`、`test_asset_library_foundation.py`、`test_jianying_draft_plan.py`、`test_jianying_native_import_package.py`、`test_jianying_probe_paths.py`、`test_p5b_storyboard_contracts.py`

## 验收标准与完成条件

- 读故障和验证失败可在诊断中区分，历史命中只做最低兼容改动，测试无真实素材或草稿，22 处命中归零。
- 前台执行表中命令，测试通过且范围命中 0。起点已有失败须附同环境及相同选择器的 f0209ef 复现和范围探针。
- 文件只改上表，使用合成夹具，不调付费接口、不跑本机测试、不 push。验证后只在子工作区提交一笔，交提交号、真实退出码、探针输出和异常取舍。

## 依赖

U02 的共享入口提交已合入本子工作区起点。按 [接口表](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md) 选用入口，禁止复制原子写实现。

## 把关约定

派发以 [要总控定](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/要总控定.md) 的 D2 决议为准。

## 查重记录

- 新增依赖：无
- 新增公共函数：无
记录：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 读失败 | 区分读取异常和验证不符，保留 pending | 异常被误当作结果为假 | 单元表 |
| DEL-25 删除前查调用闭包 | 保留真实历史消费者 | 按原名调用的测试或脚本失效 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。

## 总控裁定（把关追加）

见同目录 `要总控定.md`「总控裁定」节 D1/D2/D3，按其执行；与本任务单冲突时以裁定为准。
