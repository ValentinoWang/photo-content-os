<!-- drive-task-kind: unit -->

## 背景

制作台认得电脑端 0.4.1 的修复 1fcd54c 和机器证据 a7d5cf0 已在 origin/dev。还差给用户签的验收卡 2026-12-28-Pho_R37-accept-desktop-041。需求卡在 `acceptance/requests/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/request.json`，验收项只有 H-01、H-02，照它写，不加不改。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| CARD | `/Users/vsiyo/.local/share/task-worktrees/production-desk-card-r37/agents-results/2026-12-28/accept-desktop-041/acceptance-contract.md（新建）`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-card-r37/acceptance/human/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/checklist.md（新建）` | 参照刚递交成功的一套（只读）：`/Users/vsiyo/Desktop/创业项目/内容创作/planning-desk/agents-results/2026-12-28/agent-retry-later/`、`/Users/vsiyo/Desktop/创业项目/内容创作/planning-desk/acceptance/human/2026-W53/未-2026-12-28-PG_R307-agent-retry-later/` | 见下面「改法」逐条 | `python3 /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/design-acceptance-contract/scripts/manage_acceptance_artifacts.py check --project-root /Users/vsiyo/.local/share/task-worktrees/production-desk-card-r37 /Users/vsiyo/.local/share/task-worktrees/production-desk-card-r37/agents-results/2026-12-28/accept-desktop-041` | 验证命令退出码 0；卡目录名以「未-」开头；`handoff.json` 是 v2，`request_id` 对得上；汇报贴出验证命令的真实输出 |

- 目标层：small
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 改法

1. 写合同和清单：内容照需求卡，格式照上面那套。机器证据指向 `agents-results/2026-12-28/wheel-041/acceptance/` 已有的那份，不重跑测试。
2. 只用官方命令 `python3 /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/design-acceptance-contract/scripts/manage_acceptance_artifacts.py` 的 `bind-human`、`new`、`shots`、`handoff`、`sync-human-status`、`index`、`log`，不手写 `binding.md`、`handoff.json`。
3. 参数：`--non-blocking`、`--required-role 产品负责人`、`--estimated-minutes 5`、`--release-slice` 和 `--open-route` 照本仓库最近一张制作台卡的写法、`--invalidation-key photo.bridge.desktop-version`、`--source-commit` 写 1fcd54c 的完整提交号、`--request-id 2026-12-28-Pho_R37-accept-desktop-041`。
4. 截图：参考图用 `/Users/vsiyo/.local/share/local-html-preview/pages/2026-12-28-desktop-041/.preview/index/phone-light.png`，两项各登记一次，图注写「参考画面 · 手机截图，不是真实界面」；再走 `shots none`，原因写「要在装了电脑端的电脑上试，这里拍不到」。命令再拒绝就停下贴原文，不绕过。
5. 生成物用官方命令重算，不手改。不替用户签「通过」。
6. 允许本地提交一笔（不推送），说明第一行 `chore(acceptance): 递交 Pho_R37 认得电脑端 0.4.1 验收卡`，空一行后 `Acceptance: none — 只递交验收卡`、`Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`；被忽略的必需文件显式加入，本任务单一起提交。

- 不提交、不推送，改动留在工作区；只改上表列的文件，别的单元可能同时在改同一工作区的其他文件，不要动。
- 不跑全量，只跑上面的验证命令；本机不跑测试、不起浏览器。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| 写验收清单 | 只写步骤和预期，用户看得懂 | 把函数名写进清单 | 见上方验证命令 |
| 递交验收卡 | 只用官方命令 | 照旧卡手写，手机上读不到 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：不需要：修 bug

## 固定规则

- 工作区主人是派你的会话 b54a8573-8a90-4ee1-81e6-a7eeb850b20d，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
