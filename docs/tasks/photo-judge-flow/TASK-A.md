<!-- drive-task-kind: unit -->

## 背景

用户 2026-12-31 手机原话：「这中间的迭代 一定要固化为我们制作台选择图片判断的工作流」。方向见同目录 `03-收敛稿.md`，代码证据见 `02-只读梳理.md`。本单只做单元 A：判图多出画面短语，判图说明分版本，每一趟记住自己用的是哪一版说明和哪几条规则。

已定取舍：
1. 判图说明从文件读：`scripts/prompt-templates/photo-judge/<版本>.md`。`v1.1.md` 总控已写好，内容不改。默认版本常量 `JUDGE_PROMPT_VERSION = "v1.1"`；`photos_viewing.py` 里写死的 `MAIN_TASK_PROMPT` 长文本删掉，换成读文件，不留两份。版本号只允许 `v数字.数字`，文件缺失或读不出按「读不出」失败，错误码 `judge_prompt_unreadable`，不许回退到别的版本，也不许开始看图。
2. 模型每张必须多回一个 `picture`：字符串，去掉首尾空白后 1 到 24 字，不许换行。缺字段、超长、类型不对都按现有 `output_schema_invalid` 处理。说明里写的 6 到 18 字是给模型的目标，程序只拦 24 字以上。
3. `picture` 要过和 `reason` 一样的隐私检查：复用 `phone_pack` 现有的净化函数，不新写一套。没过的，`picture` 存空字符串，档位和理由照用，不让整趟失败。
4. `picture` 存进 `viewing/opinions.json` 每张的意见，再由 `photos_triage` 并进 `batch.json` 每张，字段名 `picture`；没有模型意见的存空字符串。旧批次没有这个字段时读成空字符串，不报错，不改旧文件。
5. 相似复判（`SIMILARITY_TASK_PROMPT` 和 `recheck` 那几步）的说明和字段不动；合并意见时保留主判的 `picture`。主判的复判沿用主判同一份说明，也要带 `picture`。
6. 每趟新增 `viewing/run.json`：`schemaVersion`、`batchId`、`promptVersion`、`promptSha256`、`rules`（本趟实际用的规则，含 `ruleId`、`text`、`createdAt`）、`rulesSha256`、`account`、`modelName`、`startedAt`。权限 0600，原子写入，在第一次调模型之前写好。
7. 断了接着跑：有进度又有 `run.json` 时，沿用里面的说明版本和规则，不重新取规则。`run.json` 读不出或和进度对不上，按现有 `viewing_progress_unreadable` 停下。旧格式进度按现有办法当作没有，重新开始；`PROGRESS_SCHEMA_VERSION` 加一。
8. 判完以后 `batch.json` 顶层加 `judgePromptVersion`、`judgeRulesSha256`，取自 `run.json`；没有的写空字符串。
9. 不动：看图固定 Antigravity 4 号、验真图、分块大小、三档数量上限、发手机的字段。不发真模型，测试全用现有的假命令。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| A | `scripts/intake/photos_viewing.py`<br>`scripts/intake/photos_triage.py`<br>`tests/test_photos_viewing.py`<br>`tests/test_photos_triage.py`<br>`tests/test_phone_desk.py`<br>`tests/test_phone_replay.py`<br>`scripts/README.md` | `photos_viewing.py` 的 `MAIN_TASK_PROMPT`、`_MAIN_REQUIRED_KEYS`、`_build_main_task_prompt`、主判输出校验、`_load_viewing_progress`、取规则和落盘那几段；`photos_triage.py` 生成 `batch_items` 和 `batch_payload` 的地方 | 按「已定取舍」1 到 9 | `cd ~/.local/share/task-worktrees/production-desk-photo-judge-flow && env RBOX_ADAPTER=~/.local/share/task-worktrees/production-desk-photo-judge-flow/.agents/skills/photo-remote-dev-box/scripts/adapter.sh RBOX_HOST=auto RBOX_WORKLOAD=backend-test ~/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/remote-dev-box/scripts/rbox run ~/.local/share/task-worktrees/production-desk-photo-judge-flow -- .venv/bin/python -m pytest -q tests/test_photos_viewing.py tests/test_photos_triage.py tests/test_phone_pack.py tests/test_phone_desk.py tests/test_phone_replay.py` | 命令退出码 0；新增用例覆盖：说明文件缺失时不调模型、`picture` 缺失和超长被拒、`picture` 没过隐私检查时存空且档位保留、`run.json` 内容和权限、断了接着跑时规则变了仍用旧规则、旧批次没有 `picture` 能照常读 |

- 目标层：medium
- 改动前这五份里 `test_photos_viewing.py` 是 26 个全过；其余四份先跑一次记下基线，再动代码。五份可以分开并行跑。
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：不需要：只改已有函数内部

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
