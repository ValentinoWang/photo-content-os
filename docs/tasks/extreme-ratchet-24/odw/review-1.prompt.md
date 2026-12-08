你是独立审阅方（第 1 轮，最多 1 轮）。只读，不改代码、不提交；只写一个文件：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/06-审阅意见.md。

只对契约审：判断这份改动有没有做到下面契约写的事，有没有引入新 bug。不推翻已定的方向，不提契约以外的改版建议。

测试专项核对（必查两条）：
1. 测试改动是否落在任务单声明的目标层（修交互问题必须落大层或组件交互）；
2. 改了产品行为时，是否在同一提交清掉了过时的普通旧断言（不碰合同测试断言）。

契约：
收敛稿 /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/03-收敛稿.md
任务单（只看其中的验收标准和完成条件）：
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U01.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U02.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U03.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U04.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U05.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U06.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U07.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U08.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U09.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U10.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U11.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U12.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U13.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U14.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U15.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U16.md
/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/TASK-U17.md

改动差异：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/review-1.diff（改动范围 40df096..HEAD）。差异可能有几十万字节，不要整份 cat：先 `git diff --stat 40df096..HEAD` 看改了哪些文件，再按文件 `git diff 40df096..HEAD -- <路径>`，长文件用 `sed -n` 分段读。

/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/06-审阅意见.md 写：
## 结论
通过 / 打回（一个词）
## 问题
逐条写：`路径:行号`、违反了契约哪一句或会出什么 bug、怎么复现。没有就写「无」。
## 越出契约的意见
你觉得该改但契约没要求的，放这里，总控裁决，不算打回理由。

写完回复 3 行以内：结论、问题条数、/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/06-审阅意见.md 路径。
