<!-- drive-task-kind: unit -->

## 背景

和 6.3A 讨论后定下两件小事（讨论记录在主检出 `docs/discussions/2027-01-01-apellea-visual-agent/`）：直出视频每镜由 Claude 写整页代码，思考强度参数传进来却被丢掉；成片停在镜头中间点「改这一镜」，播放器会跳回镜头开头，修改意见也不带时刻。基线 `origin/dev@b45b1743`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U1 强度能传到 claude | `scripts/llm.py`、`tests/test_p0_llm_and_evidence.py` | `generate_text_with_claude_cli` 拼 `args` 处 | `reasoning_effort` 有值时加 `--effort <档>`。claude 只认 low、medium、high、xhigh、max；`none`、`minimal` 换成 low，`ultra` 换成 max，其他值抛 `LLMError`（`error_code="invalid_reasoning"`），不启动进程。没传（None 或空串）就不加这个参数，不去读全局默认值，保持原行为 | `cd ~/.local/share/task-worktrees/production-desk-r46-direct-effort && .agents/skills/photo-remote-dev-box/scripts/rbox run ~/.local/share/task-worktrees/production-desk-r46-direct-effort -- .venv/bin/python -m pytest -q tests/test_p0_llm_and_evidence.py` | 替换 `subprocess.run` 断言：传 low 有 `--effort low`；不传没有；minimal 变 low；乱值报错且没起进程 |
| U2 直出写镜头可配强度并记账（依赖 U1） | `scripts/direct_video/constants.py`、`scripts/direct_video/generate.py`、`tests/test_r276_direct_video.py` | `MODEL` 旁新增 `FIRST_WRITE_EFFORT`（`str` 或 `None`，值为 `None`）；`Generator.call`、`timed_call`、`write_shot` 里那次 `timed_call(root, 'write', …)` | `call` 和 `timed_call` 加可选的 `effort=None`，有值才以 `reasoning_effort=effort` 传给 `model_call`（没值不传这个键，现有替身签名不用改）。只有 `instructionKind` 是 `initial` 且第 1 次尝试才用 `FIRST_WRITE_EFFORT`；同一次调用里检查不过的第 2 次、失败重试、按意见重写、换音乐重写、选配方都不传。`write` 阶段计时记录加 `effort` 字段，没传写 `default`。常量值先留 `None`，由总控按实测填 | `cd ~/.local/share/task-worktrees/production-desk-r46-direct-effort && .agents/skills/photo-remote-dev-box/scripts/rbox run ~/.local/share/task-worktrees/production-desk-r46-direct-effort -- .venv/bin/python -m pytest -q tests/test_r276_direct_video.py tests/test_backend_hotspots_direct_dispatch.py` | 测试把常量换成 `'low'`：首写收到 low；检查不过的第 2 次没收到；带意见重写没收到；常量为 None 时一次都没收到；`metrics.json` 写着对应档位 |
| U3 停在哪就从哪改（依赖 U2：同一工作区，跑测试时不能再推代码） | `studio/static/pages/direct.js`、`studio/static/direct-shot-detail.js`、`tests/test_direct_page_ui.py` | `selectShot`、`updateOpenDetail`；`renderShotDetail` 的 `draft`、`linesFor`、`changeList` | 打开修改面板时，同时满足这四条才算「停在镜头中间」：成片可播、视频已暂停、当前时刻落在被点的这一镜内且离镜头开头超过 0.3 秒、这一镜没有比成片更新的改动（`renderedAt` 不晚于 `output.composedAt`）。满足时不跳转，把 `{sec: 镜内秒数保留一位小数, version: 当前版本}` 作为 `moment` 传给 `renderShotDetail`；不满足时照旧跳到镜头开头，也不带 `moment`。面板里：`moment` 有效时输入框占位文字改成「第 1.5 秒这里要怎么改（可不填）」（数字按实际），发送时只给用户自己补的那句加前缀「这一镜第 1.5 秒处：」，字数统计按加了前缀后的算；没填这句就不带时刻。镜头版本变了，`moment` 作废、占位文字恢复。不加新按钮，不改布局、样式和接口。`studio/static/direct-view.js` 也调用 `renderShotDetail`，不传 `moment` 时行为不变 | `cd ~/.local/share/task-worktrees/production-desk-r46-direct-effort && .agents/skills/photo-remote-dev-box/scripts/rbox run ~/.local/share/task-worktrees/production-desk-r46-direct-effort -- .venv/bin/python -m pytest -q tests/test_direct_page_ui.py` | 页面测试覆盖：停在第 6 镜第 1.5 秒点第 6 镜，时刻不变、占位文字对、提交的请求体带前缀；停在第 6 镜点第 2 镜，跳到第 2 镜开头且占位文字是原来的；没填这句时请求体里没有时刻 |

测试只在开发机跑，本机禁止；不跑全量，全量由总控跑。

开发机由 `rbox run` 自动分配，别自己指定机器。分不到机器或环境起不来就停下，把原话报回来，不改到本机跑。测试不许真调模型。受保护的验收脚本（`scripts/direct_video/` 下带 gate 的 mjs）不改。

允许改的文件只有上表列出的 8 个。不提交、不推送，改完留在工作区给总控看。

- 目标层：组件交互
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 业务信息三问

不涉及：不新增或改写业务资料，只改调用参数和页面行为。

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：不需要：只改已有函数内部

## 固定规则

- 工作区主人是派你的会话 ad69bf63-a857-4ef7-9cb6-42e37d0953f4，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。

## 规则卡短表

- BE-11：区分没传、传错和读不到；没传保持原行为，传错要报出来，不悄悄换成别的。
- BE-33：局部读不到照实说明，不当成通过。
- FE-01：首屏不新增读取。
- FE-16：页面只留结论和动作，不加解释整句。
- 界面文字只用上表给定的两句，不自己加字。

## 汇报

最后一条消息：改动位置（文件、行号、风险）、两条验证命令的真实输出末尾和退出码、替总控定的取舍。
