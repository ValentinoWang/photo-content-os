需求卡已登记：2026-12-31-Pho_R41-cli-0-7-0（acceptance/requests/2026-W53/ 下，还没提交，和代码一起提交）。验收项只有 H-01。请接着做完 docs/tasks/cli-0-7-0/odw/task.prompt.md 的第 1～4 步和真包验证，尾注写：
Request: 2026-12-31-Pho_R41-cli-0-7-0
Verify: 2026-12-31-Pho_R41-cli-0-7-0/H-01
其余尾注（Rootcause、Lesson-Skip、Test-Purpose、Test-Atom）照 d1f13a22 的格式按这次的事实写。

代码提交后，按项目规则把验收也做完，一次到位：
- 用官方脚本 manage_acceptance_artifacts.py 做合同、机器证据、bind-human、handoff，H-01 文字照抄需求卡，非阻塞。截图：在开发机拍制作台连接状态的一张手机或电脑图作参考画面（样板看最近一张不改界面的卡 Pho_R38），图要按项目的登记规则登记（scripts/tooling/register_public_media.py）。
- 旧卡关系一次写全：先跑 harnessctl 的 acceptance candidates（范围 origin/dev..HEAD）列出全部候选，逐张给出类型和理由；已通过的写 unaffected 并让机器证据的 --machine-surface 覆盖全部范围；同一页面地址的旧卡只能有一条卡级声明，其余写条目级。理由一到两句，照实写：本次只在支持清单里加一个版本号，界面和旧版本行为不变。
- 收尾后工作区要干净。交付检查由总控跑。

真包验证一项都不能省：0.7.0 必须真的装上跑过。不推送。最后用中文一次汇报：各提交号、运行号、每条测试的退出码和条数、0.7.0 真包的 SHA-256 和跑过的用例数、候选旧卡数量和各自类型。
