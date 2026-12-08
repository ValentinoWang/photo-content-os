已完成方案和拆单。9 份任务单覆盖全部 156 处命中，文件归属无重叠，`units.py check` 返回 `OK`，9 份任务单均通过格式校验。

- [实施方案](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/04-方案.md)
- [单元清单](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/units.json)
- [接口表](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md)
- [总控裁定事项](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/要总控定.md)

03 明记跳过四问阶段，工作区没有 02。本次按 03 指定的探针快照核对源码。U01 解环、U02 补共享原子写入口，两单可并行，其余七单依赖 U02。

本次只写方案和拆单文档。业务代码与 Harness SSOT 均未修改，未提交，未执行实现阶段的远端测试或探针。业务分支 `task/photo-extreme-ratchet-24` 无已跟踪改动，Harness `dev` 有既有改动。

```worker-exit-json
{"status":"complete","done_count":9,"total_count":9,"verified_commands":[{"cmd":"python3 /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/odw/scripts/units.py check /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/units.json","exit_code":0},{"cmd":"/bin/bash -c 'for task in /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/TASK-*.md; do python3 /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/odw/scripts/lint_task.py \"$task\" --kind unit --intent diagnostic || exit; done'","exit_code":0}],"blockers":[],"unresolved":["总控裁定长驻编辑器日志的可读时机","总控确认历史剪映脚本的最小修复权限","总控核对保护测试和人工验收绑定的实际交集"]}
```