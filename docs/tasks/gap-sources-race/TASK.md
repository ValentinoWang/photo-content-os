<!-- drive-task-kind: unit -->

## 背景

开发机全量测试（`a3e729ff`，4614 过、1 条不过）里，`tests/test_board_arrange.py::test_c3_fix12_gap_sources_cleaned_on_preview_fail_cancel_and_guide_replace` 第 2169 行断言不过：第二份交接稿的任务已经是 `done`，第一份的 `gap-sources` 还在。

原因看代码得出：`studio/roughcut/application.py` 的 `_run_draft` 先写任务状态 `done`，再在 `finally` 里删旧稿的 `gap-sources`。测试一看到 `done` 就去查目录，两步之间有空当。先发布再清理的顺序是对的（发布失败时旧稿还要能用），所以改测试，不改产品代码。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U1 等清理做完再断言 | `tests/test_board_arrange.py` | `_wait_job` 旁；上述用例里第二份交接稿 `done` 之后、`assert not (guide1_root / "gap-sources").exists()` 之前 | 加一个有上限的等待（最多 10 秒，每 0.05 秒看一次目录没了没有），等完仍保留原来那句断言；超时照样不过。文件里已有同类等待就复用。别的断言一条不动。同文件里还有「任务 `done` 后立刻断言旧目录已删」的地方，一起改 | `cd ~/.local/share/task-worktrees/production-desk-inbox-naming && .agents/skills/photo-remote-dev-box/scripts/rbox run . -- .venv/bin/python -m pytest -q tests/test_board_arrange.py` | 先证明能红：临时在 `_run_draft` 删旧目录前加 0.5 秒停顿，旧测试不过、新测试过；再临时去掉删旧目录那一步，新测试不过。两处临时改动都撤掉后，这一条连跑 20 遍全过，整个文件全过 |

测试只在开发机跑，本机禁止；不跑全量。开发机由 `rbox run` 自动分配，别自己指定机器。最后留下的改动只有 `tests/test_board_arrange.py`；两处临时改动必须撤干净，用 `git diff --stat` 证明。不提交、不推送，留在工作区给总控看。

- 目标层：medium
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明哪里不同。

## 业务信息三问

不涉及：只改测试等待。

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：不需要：只改已有函数内部

## 固定规则

- 工作区主人是派你的会话 9b3a4fc3-64d3-45ad-88f7-7a811ad86369，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。

## 规则卡短表

- TEST-01：只跑直接涉及的文件。
- TEST-04：造的数据照生产形状，不为了过而缩小。
- BE-11：超时要报出来，不当成通过。

## 汇报

最后一条消息：改动位置、先红后绿的真实输出末尾和退出码、连跑 20 遍的结果、替总控定的取舍。
