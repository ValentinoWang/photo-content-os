<!-- drive-task-kind: unit -->

## 背景

第 3 波。精简素材匹配与交接包的内部解析转发。范围由 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/03-收敛稿.md` 与 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/probe-findings-by-wave.md` 决定，跨单元约定见 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/接口表.md`。收到总控分配的子工作区后，在该子工作区仓根开始。表内绝对路径用于定位父工作区的源码，实际写入其在授权子工作区的对应文件；验证命令从当前子工作区解析绝对路径。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U15 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/creative/match_materials_to_brief.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/handoff_pack.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_material_match_report_contract.py` | ARCH-15×3；match_materials_to_brief.py 67；handoff_pack.py 122；legacy_jianying/jianying_roughcut.py 165 只读判定 | 查 symbol 引用闭包。素材匹配若无正式调用方，调用点直走已有公共解析器，测试仍断言坏 fence 的结果且优先从模块实际入口触发。交接包局部 is_raw360 可直接复用 is_raw360_path。历史剪映 is_raw360_media 有 create_native_import_pack 和 generate_jianying_draft_plan 消费，登记保留。 | `/bin/bash -c 'unit_root=$(git rev-parse --show-toplevel) && cd "$unit_root" && PYTHONDONTWRITEBYTECODE=1 HARNESS_TEST_LOCAL_REASON=photo-extreme-ratchet-24 /usr/bin/nice -n 10 '"'"'/Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.venv/bin/python3'"'"' -m pytest "$unit_root/tests/test_material_match_report_contract.py" "$unit_root/tests/test_edit_handoff_pack.py" "$unit_root/tests/test_jianying_native_import_package.py" "$unit_root/tests/test_jianying_draft_plan.py" -q'` | 逐项给保留/内联证据。坏 YAML fence、普通源文件、360 保留/过滤行为和交接结果保持，现有历史剪映消费者可继续导入。 |

- 目标层：small / medium

## 验收标准

逐项给保留/内联证据。坏 YAML fence、普通源文件、360 保留/过滤行为和交接结果保持，现有历史剪映消费者可继续导入。

仅验证命令列出的本机 Python 测试，串行完成并记录真实退出码。测试数据使用独立临时路径。当前 `pytest` 可用解释器位于项目主检出，仅借用解释器。测试读取的是当前子工作区。遵照收敛稿的本机测试与禁止推送约束。已有受保护测试不改动，无授权的真实服务和真实数据不进入执行。写入仅限「单元」列内文件。

交回该单元的一笔本地提交、改动文件、验证结果、未决与实测偏差。总控负责集成和下一波放行。

## 查重记录

- 新增依赖：无
- 新增公共函数：无

复用被引用的现有入口。日期、状态及报告写法在现有业务边界内调整。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| DEL-25 · 透传层清理 | 查全调用、重导出、注册和测试替身 | 删掉跨模块直接消费者 | 见上方唯一命令 |
| TEST-04 · 定点验证 | 本机串行、临时数据、保护现有断言 | 真素材验证或改断言抹掉回归 | 见上方唯一命令 |

## 固定规则

- 工作区主人是派你的会话 c3e71002-1207-4e55-9a02-7f4b2d8e0202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
