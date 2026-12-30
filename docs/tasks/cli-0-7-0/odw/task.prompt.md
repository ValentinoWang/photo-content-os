在制作台工作区 /Volumes/PDWork/worktrees/production-desk-cli-0-7-0 里，让制作台认得电脑端 mediapilot 0.7.0。策划台 1.5.0 要带 0.7.0 上线，发布工具查到制作台 dev 的 SUPPORTED_WHEEL_VERSIONS 里没有它，不让发。

照上次认 0.6.0 的提交 d1f13a22 做（git show d1f13a22）：
1. scripts/constants.py 的 SUPPORTED_WHEEL_VERSIONS 加 "0.7.0"。
2. tests/test_p1a_installed_watch.py：文档说明加 0.7.0；「没列的版本仍被拒绝」那条改成用 0.8.0。
3. tests/test_p1a_studio_project_pick.py：版本分支加 0.7.0。
4. 查 0.7.0 相比 0.6.0 有没有动制作台用到的接口：对照策划台工作区 /Volumes/PDWork/worktrees/planning-desk-radar-data-api 的 git diff v1.4.0 HEAD -- apps/media/agent packages/media/python/media_model/agent_operations.py（只读）。预期只多了 radar search、usage data-api 两条命令和 radar hot 的说明。真动了就停下告诉我。

真包验证（必须用真的 0.7.0 安装包，不许用假包代替）：
- 在 /tmp 下新建目录，从策划台工作区的 apps/media/agent 用 python -m pip wheel . --no-deps 构建 0.7.0 安装包（构建产物不要留在策划台工作区，构建后确认它 git status 干净）。
- 按制作台现有办法（看技能 .agents/skills/photo-remote-dev-box 和 scripts/tooling/full_suite.py 里 P1A_AGENT_WHEEL、photo-rbox/wheels 怎么用）在开发机跑 test_p1a_installed_watch.py、test_p1a_studio_project_pick.py、test_phone_transfer.py、test_desk_connect.py，参数化里 0.7.0 必须真的装上、真的跑过，不许跳过。不要覆盖或删除 ~/.local/share/photo-rbox/wheels/ 里已有的包；0.7.0 需要放进去就放，汇报里写明它的 SHA-256（正式发布时发布工具会用发布包里的那份替换）。
- 再跑这几个文件牵涉的静态检查。

提交一笔，标题「fix(bridge): 制作台认得电脑端 0.7.0」，尾注照 d1f13a22 的格式，Request/Verify 先看项目的提交检查要求：能按已有规则写成不需要新卡的就照规则写，确实需要需求卡就停下告诉我缺什么，不要借用不相干的卡。本目录 docs/tasks/cli-0-7-0/ 的说明一起提交。

不推送。本机不跑测试。不访问收费接口，不读钥匙串。工作区主人是会话 92730dbf-3237-49eb-a8c7-a74666ed69da，你不运行 claim、adopt。前台等到真实退出码。最后用中文汇报：提交号、每条测试命令的退出码和条数、0.7.0 真包有没有跑过、尾注怎么写的和理由。
