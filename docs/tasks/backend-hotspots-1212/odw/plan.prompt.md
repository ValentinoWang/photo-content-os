你是 Codex sol。只读查代码，不修改代码、不提交。在同一条线程里先出方案，再拆单，中间不停下。

结论以收敛稿为准：~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md
四问梳理原稿 ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/02-四问梳理.md 只用来核对事实（文件、行号），不采纳收敛稿已否决的建议。收敛稿末尾的「代码证据」已经列了位置，先用它，不要重新全仓扫描。

1. 写方案到 ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md：方案、改动清单、风险、要总控定的事。
2. 拆单：每个单元是一笔可单独提交的改动，附一条验证命令。会话号为 01a26a08-e51f-7941-a9e4-b53c2680df46，输出目录为 ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units。
   每个单元先用 python3 ~/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/odw/scripts/init_task.py ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-<id>.md --kind unit --session 01a26a08-e51f-7941-a9e4-b53c2680df46 生成任务单再填写；文件和验证命令写绝对路径；任务单写明验收标准和完成条件。
   写 ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/units.json，schema 1，顶层另加 "odw": "~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw"；字段要求同现行拆单（id、task、mode、files、depends_on、verify、intent、worker、model、state 等，未启动 state 为 pending，未定字段为 null，intent 只能是 mechanical 或 diagnostic）。

拆单契约：每单写明写集白名单；显式列出依赖边 depends_on[].needs，写明等待的产物。样例：A→C（C 等 A 的产物），B+C→D（D 分别等 B 和 C 的产物）。
跨线共享接口表须列：负责人 | 入参 | 返回 | 错误码；每个共享文件只能有唯一负责人。旧断言的演进须获授权并写明依据，未授权的旧断言禁止列为可改。
拓扑默认推荐单主控 + ODW 就绪队列；多主控仅为显式配置选项。
   跨单元调用写 ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/接口表.md；拿不准的写 ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/要总控定.md。
3. 写完运行 python3 ~/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/odw/scripts/units.py check ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/units.json，修到 OK 为止。
