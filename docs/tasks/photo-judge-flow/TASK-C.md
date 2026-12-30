<!-- drive-task-kind: unit -->

## 背景

用户 2026-12-31 手机要求：判图要固化进制作台，不能和整理台现有的打标签互相违背；打标签是重一点的事，后做。现在两边各判一次三档，说明还不一样。本单做单元 C：打标签和整理台沿用判图结果。方向见 `03-收敛稿.md`，每处位置见 `02-只读梳理.md` 第三节。单元 A、A2、B 已提交。

已定取舍：
1. 新文件 `scripts/intake/photo_judgment.py` 提供只读的 `load_judgments`：按原片内容摘要查判图结果。文件夹来源直接用 `folder:sha256:` 里的摘要；图库来源用取回原片的账本对应摘要，账本里没有的就查不到，不拿小图摘要冒充。
2. 每条结果带：档位、理由、画面短语、`flaw`、是谁定的（人工或判图）、说明版本。同一张有多次判图时，人工决定优先，其次取最近一次。批次读不出时照实报「读不出」，不当成没判过，也不让整理台整页打不开：这一张按没有判图结果处理，同时在结果里带上读不出的计数。
3. 取值次序逐字段都是：整理台里的人工修改，其次手机上的人工改判，其次判图，最后打标签的模型。适用于 `tier`、`tierReason`、`picture`。`scene`、`facts`、`story`、`fit`、`tags`、`segments` 照旧，不受影响。
4. 已有判图或人工档位的，不再受「特别好不超过一成」这类数量限制，也不再被降档：`select_repeat_photo_groups.assign_tiers`、`footage_tiers.suggest_tiers` 都跳过它们，数量限制只算没判过的。连拍、在用、重复这些保护只决定能不能真的动文件，不改档位。
5. 已有自己画面短语的，不被连拍代表的短语覆盖。
6. 判图给的短语不写进人工字段，免得后面误以为已经打过标签而跳过补标签。
7. 打标签的模型不再给已判过的照片重新定档；说明里的「特别好不超过一成」只对没判过的生效。
8. 文件夹来源判成「建议删」的，整理台照常显示档位和理由，但不进待处理删除的列表，用户另外点头才动。
9. 归档时 `tierBy` 写真实来源（人工、判图、打标签），不再一律写 `archive_batch`；已有的旧记录不回填。人工写过的事实不被归档覆盖。
10. 打标签用哪家模型、怎么切视频、标签类别都不动。没有判图结果时，所有行为和现在一样。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| C | 新建 `scripts/intake/photo_judgment.py`<br>`scripts/media_ops/rename_media_file.py`<br>`scripts/media_ops/footage_models.py`<br>`scripts/intake/select_repeat_photo_groups.py`<br>`scripts/intake/footage_tiers.py`<br>`scripts/intake/inbox_desk.py`<br>`scripts/intake/archive_batch.py`<br>`scripts/intake/asset_library_index.py`<br>`scripts/prompt-templates/file-rename-prompt.md`<br>新建 `tests/test_photo_judgment.py`<br>对应的现有测试文件<br>`scripts/README.md` | `02-只读梳理.md` 第三节列的位置 | 按「已定取舍」1 到 10 | `cd ~/.local/share/task-worktrees/production-desk-photo-judge-flow && env RBOX_ADAPTER=~/.local/share/task-worktrees/production-desk-photo-judge-flow/.agents/skills/photo-remote-dev-box/scripts/adapter.sh RBOX_HOST=auto RBOX_WORKLOAD=backend-test ~/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/remote-dev-box/scripts/rbox run ~/.local/share/task-worktrees/production-desk-photo-judge-flow -- .venv/bin/python -m pytest -q tests/test_photo_judgment.py tests/test_footage_naming.py tests/test_photos_triage.py` | 命令退出码 0，另跑 `rg -l` 查出的所有引用了被改函数的测试文件也全过；新增用例覆盖：四层次序逐字段、同一张多次判图取哪次、批次读不出不拖垮整理台、判过的不受数量限制、连拍不覆盖短语、文件夹来源的建议删不进删除列表、归档写真实来源、没有判图结果时和改动前一样 |

- 目标层：large
- 改动前先用 `rg -l` 找出引用被改函数的测试，跑一次记下基线；分组并行跑。
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 查重记录

- 新增依赖：无
- 新增公共函数：load_judgments

记录：`reuse-check-c.md`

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
