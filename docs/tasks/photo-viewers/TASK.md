<!-- drive-task-kind: full -->

## 背景

用户 2026-12-31：「未来 ags、ccs 和 cdx 都有可能看，目前我们定的是 ags 4，但是未来都有可能开放……在我们现在有的这个单模上跑通」（语音转文字，已按读音还原）。
现在看图账号和模型写死在 `scripts/intake/photos_viewing.py:54-55`，命令、环境、断点续跑、结果记录都直接引用这两个常量。要整理成「一张登记表 + 每家一个适配」，现在只开 Antigravity 4 号，行为不变。
另外修一个已查实的判错：说明书 `scripts/prompt-templates/photo-judge/v1.3.md:18` 要求同动作里没选上的放「可能有用」，`scripts/intake/photos_triage.py:626-640`、`:920-927` 却判成「建议删」。

## 不要动

- 不真跑、不调付费接口。不真调任何看图模型，不打开真素材目录、照片库或外接盘；看图用假命令和合成图。不推送。本仓库是公开的，代码、测试和文档里不写本机绝对路径、真实照片名、人名。
- 每个单元做完单独本地提交，再做下一个。汇报按单元写：改了哪些行、先红后绿的证据、替总控定的。
- `scripts/intake/photo_judge_eval.py`、`scripts/intake/phone_sync.py`、`photos_triage.py` 里 `record_decisions` 和统计部分归另一条线，不改。素材库通用的删除规则（`footage_tiers.apply_tiers`、`undo_tiers`）不改。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| A 看图入口与同动作落选 | 新建 `scripts/intake/photo_viewers.py`<br>新建 `tests/test_photo_viewers.py`<br>`scripts/intake/photos_viewing.py`<br>`tests/test_photos_viewing.py`<br>`tests/test_photo_judge_eval.py`<br>`scripts/README.md`<br>`scripts/intake/photos_triage.py`<br>`tests/test_photos_triage.py` | 见「步骤」 | 按「步骤」从上到下做，每步单独提交 | `~/.photo-content-os/evidence/photo-judge-ruler/test.sh photo_viewers photos_viewing photos_triage phone_desk phone_pack photos_folder` | 退出码 0，且「步骤」里每条完成条件都满足 |

- 目标层：small
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 步骤

- **A1 看图入口登记表**
  - 位置：常量（`tests/test_photo_judge_eval.py` 只改引用常量的那行）、`_prepare_account4_env`、`_run_cli_in_dir`、`_fail`、进度与 `run.json` 校验、返回值
  - 改法：见取舍裁定 1～6
  - 这一步的验证：`~/.photo-content-os/evidence/photo-judge-ruler/test.sh photo_viewers photos_viewing`
  - 完成：退出码 0；现有 ags 4 号的命令行参数和环境逐项不变；未开放的两家在打开图片、建临时目录、起进程之前就返回 `viewer_not_authorized`；旧进度文件能续跑
- **A2 同动作落选回中档（依赖 A1）**
  - 位置：`resolve_similarity_group`、合并建议那段、复看候选和一致性判断
  - 改法：见取舍裁定 7～9
  - 这一步的验证：`~/.photo-content-os/evidence/photo-judge-ruler/test.sh photos_triage photos_viewing phone_desk phone_pack photos_folder`
  - 完成：退出码 0；六类都有测试：普通落选、闭眼有替代、闭眼无替代、不同动作、实况照片、硬缺陷；普通落选不再出现「建议删」

## 执行顺序

单元在同几个文件上接着改，必须一条线程按顺序做。每组 1 个单元；一个单元的验证最多跑 2 次；连续 2 次不过就停下，把报错对应到单元写进汇报。

## 业务信息三问

- 以哪份为准：看图入口以新建的 `photo_viewers.py` 登记表为准，原来两个常量删掉或只从登记表取值，不留两份。
- 谁能改：只有改代码；没有环境变量、命令行参数或配置文件能打开未开放的一家。
- 人改过再重跑还在吗：不碰人工决定；A2 只改机器建议，已有人工档位优先，沿用现有测试。

## 查重记录

- 新增依赖：无
- 新增公共函数：`photo_viewers.resolve_viewer`、`photo_viewers.build_command`、`photo_viewers.prepare_env`、`photo_viewers.run_in_dir`

记录：reuse-check.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| TEST-01 选这一轮跑哪些测试 | 改动中只跑直接涉及项，含扫全目录测试及选中测试所属门禁。提交前跑模块、受保护验收测试和点名门禁。推集成分支按改动选，不跑整套前端或… | 违反 TEST-01 | 见上方验证命令 |
| BE-11 读配置、凭据或外部数据出错时 | 区分确实缺失、不可读、降级、处理中和未知；读取成功且为空才报缺失，保留真实原因，只有用户能修的情况才给相应入口 | 违反 BE-11 | 见上方验证命令 |
| TEST-04 给预算或回归测试造数据 | 按生产类型、状态、关联分布及字段真实形状造数。缩小时成功、失败、空、无权限各分支至少一例。二进制夹具排空文件和 Git LFS 指… | 违反 TEST-04 | 见上方验证命令 |
| OPS-05 写 shell 脚本 | 删除式同步先取回核对独有产物，失败传退出码停远端执行。｜ tee 开 pipefail 或直写文件。set -e 下 git ad… | 违反 OPS-05 | 见上方验证命令 |

## 取舍裁定

1. 登记项是只读数据类，字段：`viewer_id`、`tool`（`ags`、`ccs`、`cdx`）、`account`、`model`、`enabled`、`authorization`（谁在哪天允许看什么）。登记三条：`ags-4`（`gemini-helium-high`，开放）、`ccs-3`（`claude-opus-5-6`，不开放）、`cdx-2`（`gpt-6.3-astra`，不开放）。
2. `resolve_viewer(None)` 固定返回 `ags-4`。点名没开放的返回错误码 `viewer_not_authorized`，提示写「这家还没开放看照片」。任何失败都不自动换另一家、另一个号或另一个模型。
3. `view_batch` 加可选参数 `viewer_id`，默认 `None`。账号停用、没登录、串号等现有检查里只对 `ags` 适用的部分移进它的适配里，错误码不变。
4. 三家的命令和环境都要实现，并用假命令测到「参数对、只在临时目录里干活、按时停、结果文件走同一套严格解析和假图核对」。`ccs` 用 `claude -p`，环境设 `CLAUDE_CONFIG_DIR`；`cdx` 用 `codex exec`，环境设 `CODEX_HOME`，常速，写权限只给临时目录。两家都要去掉环境里的按量付费密钥，避免走到付费接口。没真跑过的在代码说明和 README 里写明「没有实测过」。
5. `run.json`、进度和编号对照里多写 `viewerId` 和 `tool`。续跑要求同一家、同一号、同一模型。没有 `viewerId` 的旧文件，账号是 4 且模型对得上时按 `ags-4` 处理。
6. `run_in_dir` 是不依赖照片批次的函数：输入一个已放好图片和说明的目录，跑完返回错误码或成功，结果文件留在目录里由调用方解析。后面看视频分段会复用。
7. 「同动作让位」和「有缺陷可以建议删」分开表达，不能再共用 `cut`。让位的最高到「可能有用」，保留 `keepAssetId` 和组内关联，理由照现有写法。
8. 闭眼、没拍到人且组内有更好的一张，仍可进「建议删」，仍要过第二遍复看；没有更好的，留「可能有用」并标拿不准。
9. 原来断言「普通落选进建议删」的测试按新规则改，汇报里逐条列出。不同动作的都留，这条不许变。

## 固定规则

- 工作区主人是派你的会话 aa778d41-4b63-46b5-9635-d987eaca4f19，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
