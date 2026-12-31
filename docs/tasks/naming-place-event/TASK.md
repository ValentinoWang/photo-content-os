<!-- drive-task-kind: full -->

# 照片视频起名：地点和事件都要写

## 背景

用户 2026-12-31 手机原话：「不是指命名地点就行了，这没有任何意义，地点事件这些都要有，而且事件的命名方式这些你到底看看这些都要体现」。现在规则文档、说明书和起名函数都写「地点或活动」二选一，照着起出来的名字只有地点。

## 不要动

- 界面 `studio/static/` 不改：一格拆两格要先出稿，由总控另派。
- 不看任何照片视频，不打开素材目录、照片库和外接盘；不批量改旧文件；不推送。
- 仓库公开：不写真实人名、本机绝对路径、真实照片名，例子用编的。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| 地点和事件都写 | `scripts/intake/photos_triage.py`、`scripts/prompt-templates/judge-rulebook/render.py`、`scripts/prompt-templates/judge-rulebook/rules.json`、`scripts/prompt-templates/file-rename-prompt.md`、`scripts/prompt-templates/batch-rename-plan-prompt.md`、`scripts/prompt-templates/clip-content-prompts.md`、`scripts/prompt-templates/icloud-asset-delivery-prompt.md`、`scripts/media_ops/validate_media_decisions.py`、`scripts/media_ops/archive_rename.py`、`scripts/media_ops/rename_media_file.py`、`scripts/intake/archive_batch.py`、`docs/project-materials.md`、`docs/decision-tables/frequent-decisions.md`、`docs/automation-checklist.md`、`docs/icloud-photos.md`、`docs/platform-and-cloud-boundaries.md`、`docs/terminology-and-layout.md`、`docs/terminology-manifest.json`、`scripts/README.md`、`tests/test_photos_triage.py`、`tests/test_photos_viewing.py`、`tests/test_footage_naming.py` | `archive_stem_for_item`；说明书里 `picture`、`info.event`、`info.place` 的写法；各文档含「地点或活动」的行 | 照取舍裁定 1～6 | `~/.photo-content-os/evidence/naming/check.sh` | 新用例先红后绿：地点事件都有、缺事件、缺地点、空词、比赛号码、旧名字照读；`git grep -n '地点或活动' -- scripts docs` 只剩讲历史或界面现状的行并逐行说明 |

- 目标层：small
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 业务信息三问

- 以哪份为准：起名规则以 `docs/project-materials.md` 第十四节为准，其他文档和说明书和它一致
- 谁能改：规则由总控按用户原话改；用户改过的名字以用户的为准
- 人改过再重跑还在吗：在，这次不碰已有文件名

## 查重记录

- 新增依赖：无
- 新增公共函数：无

不需要：只改已有函数 archive_stem_for_item 内部和说明文字，没有新文件、新函数和新依赖

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 读配置、凭据或外部数据出错时 | 区分确实缺失、不可读、降级、处理中和未知；读取成功且为空才报缺失，保留真实原因，只有用户能修的情况才给相应入口 | 违反 BE-11 | 见上方验证命令 |
| OPS-05 写 shell 脚本 | 删除式同步先取回核对独有产物，失败传退出码停远端执行。｜ tee 开 pipefail 或直写文件。set -e 下 git ad… | 违反 OPS-05 | 见上方验证命令 |

## 取舍裁定

1. 文件名 `日期_地点_事件_画面_序号`，归档目录 `素材归档/<年份>/<日期>_<地点>_<事件>/`。「地点或活动」二选一作废；旧名字照旧能读。
2. 地点写到叫得出名字的一级；拿不准写到城市；截图写「手机截图」「电脑截图」。
3. 事件：正式活动用全名，带年份或届次；其他写做了什么（修电动车坐垫）。不用「日常、资料留存、随拍、记录、打卡、留档」这类空词。认不出就空着并标出来请人补，不编。
4. 画面 2 到 8 个字，谁或什么加在做什么；不重复地点和事件；同一画面用同一个词，序号接着编；比赛写号码布加动作，最多 12 个字，号码只抄看得清的。第十四节里互相矛盾的旧句改成新规则。
5. `archive_stem_for_item` 地点、事件两段都要；缺哪段让调用方知道缺哪段，不悄悄用另一段顶上。规范版本不升，`rules.json` 的 `log` 加一行；回放样例不许因此变。
6. `archive_batch.py`、`archive_rename.py`、`rename_media_file.py` 先只读核对：目录和名字多一段时会不会认错地点；会认错就补一条能复现的用例，只改认错那几行。

## 固定规则

- 工作区主人是派你的会话 aa778d41-4b63-46b5-9635-d987eaca4f19，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
- 提交说明末尾带 `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`。测试在开发机跑，长任务用 `rbox wait` 前台等。
