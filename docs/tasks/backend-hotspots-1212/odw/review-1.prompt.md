你是独立审阅方（第 1 轮，最多 1 轮）。只读：可运行查看类命令（`git diff`、`git log`、`rg`、`sed`）核对上下文；不改业务代码、不提交，也不运行项目脚本和测试；只写一个文件：~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/06-审阅意见.md。

只对契约审：判断这份改动有没有做到下面契约写的事，有没有引入新 bug。不推翻已定的方向，不提契约以外的改版建议。

测试专项核对（必查两条）：
1. 测试改动是否落在任务单声明的目标层（修交互问题必须落大层或组件交互）；
2. 改了产品行为时，是否在同一提交清掉了过时的普通旧断言（不碰合同测试断言）。

去噪三原则：
1. 依据标「已查证」或「推测」；未核实不定罪，提疑点前先核对调用方和既定设计。
2. 每条问题写清当前项目用法下的触发路径；说不出触发路径的不报，不报纯代码风格。
3. 同根因合并为一条，列出所有同类位置和表现；级别按最重的算（高 / 中 / 低），违反契约单独标「契约违规」，不拆碎凑条数。

契约：
收敛稿 ~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md
任务单（只看其中的验收标准和完成条件）：
~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-A.md
~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-B.md
~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-C.md
~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-D.md
~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-E.md
~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-F.md
~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-G.md
~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/units/TASK-H.md

改动差异：~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/review-1.diff（改动范围 856a683）。差异可能有几十万字节，不要整份 cat：先 `git diff --stat 856a683` 看改了哪些文件，再按文件 `git diff 856a683 -- <路径>`，长文件用 `sed -n` 分段读。

~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/06-审阅意见.md 写：
## 结论
通过 / 打回（一个词）
## 问题
逐条写：级别、依据（已查证 / 推测）、触发路径、`路径:行号`、违反了契约哪一句或会出什么 bug、怎么复现。没有就写「无」。
## 越出契约的意见
你觉得该改但契约没要求的，放这里，总控裁决，不算打回理由。

写完回复 3 行以内：结论、问题条数、~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/06-审阅意见.md 路径。
