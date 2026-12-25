<!-- drive-task-kind: unit -->

## 背景

用户 2026-12-25 手机原话：「请用ags 1 helium按照这个去修改 简单即可」。两处改动：右栏 AI 框里的参考换成「叠着的小图块＋N 样参考」，和「一键改好」并排；整理台三个小页（说几句、入库、建议删）的页头改成和项目页同一套。
工作区：`production-desk-pdesk-two-spots`（任务工作区）（起点 5e89471）。只在这里改。
下面的改法已经定死，照做，不另想方案，不顺手改别的。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U1 页头和参考块 | `studio/static/ui/scriptframe.js`、`studio/static/ui/workframe.js`、`studio/static/pages/inbox-put.js`、`studio/static/pages/inbox-ask.js`、`studio/static/pages/inbox-cut.js`、`tests/test_script_frame_ui.py`、`tests/test_inbox_hub_ui.py`、`tests/test_inbox_ask_ui.py`、`tests/test_inbox_cut_ui.py` | scriptframe.js 149～156、262、815～940、1164～1176 行；各页 `lhd`、`back`、`lsw` | 见同目录「改法.md」三节 | `bash docs/tasks/pdesk-two-spots/verify.sh` | 退出码 0，且改法每一条都在差异里 |

- 目标层：组件交互
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。

不许碰：`studio/static/styles.css`、`studio/static/pages/inbox.js`、`studio/static/pages/inbox-done.js`、`tests/test_inbox_browser_walk.py`、`tests/test_inbox_done_ui.py`、`tests/test_page_class_names.py`、`inbox-cut.js` 里 `.inbox-cut{padding-bottom:120px}` 那一行、`inbox-put.js` 里小图排布和「特别好」的样式。别的会话正在改这些。
不起浏览器、不跑浏览器测试，那部分由总控在开发机上跑。不提交 git，改完留在工作区。

逐条改法在 `docs/tasks/pdesk-two-spots/改法.md`，U1、U2、U3 三节都要做完。

## 查重记录

- 新增依赖：无
- 新增公共函数：无（`ensureStyles` 只是加 `export`）

记录：不需要：只改已有函数内部

## 规则卡短表

| 编号 | 必须做到 |
| --- | --- |
| BE-11 | 参考读不到（`refs.error`）写「参考暂时读不到」，不许当成「没有参考」写「加参考」 |
| FE-15 | 颜色、字号只用现有令牌，不写死色值和字号 |
| TEST-01 | 只改直接涉及的断言，不顺手改别的 |

## 固定规则

- 工作区主人是派你的会话 f8aa4f9f-c9d0-4a1e-836a-05c5cdbab2f5，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
