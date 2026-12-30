<!-- drive-task-kind: unit -->

## 背景

用户 2026-12-31 手机要求：没拍到人、闭眼这类有大问题的赶紧删，其余冷处理。规则见 `03-收敛稿.md` 的「批量挑和大问题」。本单做单元 A2：判图多一个字段 `flaw`，默认说明换成 v1.3，并把「特别好」改成多次投票。单元 A 已提交（f8a518fd）。

已定取舍：
1. 说明 `scripts/prompt-templates/photo-judge/v1.3.md` 总控已写好，内容不改。默认版本改成 `v1.3`，`v1.1.md` 留着，旧进度按 `run.json` 里的版本续跑。
2. 每版说明要哪些字段由一张表定：`v1.1` 没有 `flaw`，`v1.3` 必须有。没登记的版本按 `judge_prompt_unreadable` 停。
3. `flaw` 只许六个值：误拍、糊、闭眼、没拍到人、挡住、无。`tier` 是建议删时 `flaw` 不许是「无」，不是建议删时必须是「无」；不符合按 `output_schema_invalid` 处理。
4. `flaw` 存进 `opinions.json` 和 `batch.json` 每张；没有的存空字符串，旧批次照常读。
5. 分组以后由程序再核一次：`flaw` 是「闭眼」或「没拍到人」，而同组里没有另一张不是建议删的，就降成可能有用，标拿不准，理由不改。放在现有「组里至少留一张」那段逻辑旁边，不另起一套分组。
6. 多次投票不在本单做。
7. 不动：Antigravity 4 号、验真图、分块、发手机的字段。不调真模型。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| A2 | `scripts/intake/photos_viewing.py`<br>`scripts/intake/photos_triage.py`<br>`tests/test_photos_viewing.py`<br>`tests/test_photos_triage.py`<br>`tests/test_phone_desk.py`<br>`tests/test_phone_replay.py`<br>`scripts/README.md` | `photos_viewing.py` 的 `MAIN_TASK_PROMPT`、`_MAIN_REQUIRED_KEYS`、`_build_main_task_prompt`、主判输出校验、`_load_viewing_progress`、取规则和落盘那几段；`photos_triage.py` 生成 `batch_items` 和 `batch_payload` 的地方 | 按「已定取舍」1 到 7 | `cd ~/.local/share/task-worktrees/production-desk-photo-judge-flow && env RBOX_ADAPTER=~/.local/share/task-worktrees/production-desk-photo-judge-flow/.agents/skills/photo-remote-dev-box/scripts/adapter.sh RBOX_HOST=auto RBOX_WORKLOAD=backend-test ~/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/remote-dev-box/scripts/rbox run ~/.local/share/task-worktrees/production-desk-photo-judge-flow -- .venv/bin/python -m pytest -q tests/test_photos_viewing.py tests/test_photos_triage.py tests/test_phone_pack.py tests/test_phone_desk.py tests/test_phone_replay.py` | 命令退出码 0；新增用例覆盖：v1.1 续跑不要求 `flaw`、v1.3 缺 `flaw` 被拒、`tier` 和 `flaw` 对不上被拒、没登记的版本不调模型、闭眼但同组没有更好的降成可能有用并标拿不准、有更好的保持建议删、旧批次照常读 |

- 目标层：medium
- 改动前五份全过；改完五份分开并行跑。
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
