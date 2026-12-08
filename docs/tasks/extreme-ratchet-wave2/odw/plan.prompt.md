你是 Codex sol。只读查代码，不修改代码、不提交。在同一条线程里先出方案，再拆单，中间不停下。

结论以收敛稿为准：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md
四问梳理原稿 /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/02-四问梳理.md 只用来核对事实（文件、行号），不采纳收敛稿已否决的建议。收敛稿末尾的「代码证据」已经列了位置，先用它，不要重新全仓扫描。

1. 写方案到 /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/04-方案.md：方案、改动清单、风险、要总控定的事。
2. 拆单：每个单元是一笔可单独提交的改动，附一条验证命令。会话号为 c3e72002-1207-4e55-9a02-7f4b2d8e2202，输出目录为 /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units。
   每个单元先用 python3 /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/odw/scripts/init_task.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/TASK-<id>.md --kind unit --session c3e72002-1207-4e55-9a02-7f4b2d8e2202 生成任务单再填写；文件和验证命令写绝对路径；任务单写明验收标准和完成条件。
   写 /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/units.json，schema 1，顶层另加 "odw": "/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw"；字段要求同现行拆单（id、task、mode、files、depends_on、verify、intent、worker、model、state 等，未启动 state 为 pending，未定字段为 null，intent 只能是 mechanical 或 diagnostic）。
   跨单元调用写 /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md；拿不准的写 /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/要总控定.md。
3. 写完运行 python3 /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/odw/scripts/units.py check /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/units.json，修到 OK 为止。
