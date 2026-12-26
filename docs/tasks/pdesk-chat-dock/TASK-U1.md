<!-- drive-task-kind: unit -->

## 背景

用户 2026-12-26 看制作台整页图，指出两处位置不对：
1. 右边「和 AI 说」那一栏，输入框停在中间，下面空一大截；用户要对话框往下放。
2. 整页图里，左边侧栏底部的「策划台已连上」卡片停在半空。真页面里它贴着窗口底部，是拍图时把侧栏高度钉成了原窗口高度。

认可的样式在同目录 `design.css`（总控已在 1594×884、1920×1065、1920×1243、1280×720、390×844 看过）。设计稿的 `.dock` 对应产品的 `.sf-dock-slot`。

用户看过预览后又定了一次：昨天说过的几句、对话和小按钮留在上面，只有彩色输入框贴底。以同目录 `design.css` 为准，下面写「整块贴底」的地方作废。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U1 右栏对话贴底 | `studio/static/ui/scriptframe.js`、`tests/test_script_frame_ui.py` | `.sf-root .aux` 样式段、`auxAi.append`、`insertBefore(aiBox, roBox)`、`nowTalk.replaceChildren()` | 见「U1 细则」 | `cd ~/.local/share/task-worktrees/production-desk-pdesk-chat-dock && ~/.local/share/task-worktrees/production-desk-pdesk-chat-dock/.agents/skills/photo-remote-dev-box/scripts/rbox run ~/.local/share/task-worktrees/production-desk-pdesk-chat-dock -- .venv/bin/python -m pytest -q tests/test_script_frame_ui.py tests/test_script_page_ui.py tests/test_board_page_ui.py tests/test_plan_page_ui.py` | 见「U1 验收」 |

- 目标层：组件交互
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

- 只做 U1。同一工作区另一条线程在做另一张单，它的文件不碰。

### U1 细则

- `auxAi` 里加一层 `div.sf-chat`，把 earlierDetails、nowTalk、triesWrap、aiBox、roBox 全放进去。重新插回 aiBox 的那一行要改成插到这一层里，不然只读切回可编辑会抛错。
- 样式照 `design.css` 搬，选择器都加 `.sf-root`，`.chat` 改名 `.sf-chat`，只在 `min-width:1181px` 生效；1180 以下和手机一个像素都不变。
- `.sb.off` 时右栏仍然隐藏；「版本」「参考」两个标签的内容仍从上往下排。
- 对话内容真的变了才把 nowTalk 滚到最底；内容没变的定时刷新不动用户的滚动位置。
- 底部操作条没有内容时（`.sf-dock-slot:empty`），输入框离窗口底部 14px，不留操作条的空位。

### U1 验收

测试里用真浏览器量，不只查样式字符串：
- 1594×884、1920×1065，分镜页内容比窗口长：页面在顶部和滚到底时，输入框底边都在操作条顶边上方 8–40px，且不与标签相交。
- 1280×720：「之前说过」那一行不与标签相交。
- 长对话（10 条以上）：对话区内部滚动，打开时在最底；用户往上滚后刷新同样内容，滚动位置不变。
- 只读切到可编辑：输入框回来，草稿还在，没有报错。
- 390×844：右栏位置和高度与改前相同。

每组 1 个单元；验证失败最多改 1 次重跑；仍失败就停下交回，不接着试。

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：不需要：只改已有函数内部

## 规则卡短表

| 规则 | 必须做到 |
| --- | --- |
| FE-15 | 只改这一栏，不动全局令牌和其他页 |
| TEST-01 | 只跑直接改到的测试文件，不跑全量 |
| BE-11 | 读不到对话时保持原来的提示，不当成没有 |

跑测试用 `.agents/skills/photo-remote-dev-box/scripts/rbox`，用法见同目录上一级的 `SKILL.md`；不在本机开浏览器。不提交、不推送，改动留在工作区由总控验收。不真调任何收费接口。

## 固定规则

- 工作区主人是派你的会话 da2707a1-1f81-4f3d-a351-d5eb5adca06f，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
