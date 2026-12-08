<!-- drive-task-kind: unit -->

## 背景

第 2 波。将项目桥接、归档和编辑交接的收据改为原子写。范围由 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/03-收敛稿.md` 与 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/probe-findings-by-wave.md` 决定，跨单元约定见 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/接口表.md`。收到总控分配的子工作区后，在该子工作区仓根开始。表内绝对路径用于定位父工作区的源码，实际写入其在授权子工作区的对应文件；验证命令从当前子工作区解析绝对路径。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U06 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/bridge/migrate_content_os.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/editors/chatcut_handoff.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/execution.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/archive_project.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/intake/project_bootstrap.py` | REL-23×8；migrate_content_os.py 169；chatcut_handoff.py 66,123,149,157；execution.py 22；archive_project.py 180；project_bootstrap.py 401 | 逐点复用 scripts/media.py 已有原子入口，保留已编码 JSON 的格式与异常边界。保留工作区初始化的拒冲突、归档与 ChatCut 各阶段写序和 dry-run。检查需要先存在父目录的调用点使用 create_parent=False。 | `/bin/bash -c 'unit_root=$(git rev-parse --show-toplevel) && cd "$unit_root" && PYTHONDONTWRITEBYTECODE=1 HARNESS_TEST_LOCAL_REASON=photo-extreme-ratchet-24 /usr/bin/nice -n 10 '"'"'/Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.venv/bin/python3'"'"' -m pytest "$unit_root/tests/test_migrate_content_os_v2.py" "$unit_root/tests/test_chatcut_mcp.py" "$unit_root/tests/test_archive_project.py" "$unit_root/tests/test_p2_photo_remaining.py" "$unit_root/tests/test_media_common_io.py" -q'` | 8 个旧覆盖调用全部迁移，原字节格式与多次运行结果一致。ChatCut 使用替身，归档和项目引导使用临时项目；共享原子写入测试覆盖序列化及替换失败。 |

- 目标层：small / medium

## 验收标准

8 个旧覆盖调用全部迁移，原字节格式与多次运行结果一致。ChatCut 使用替身，归档和项目引导使用临时项目；共享原子写入测试覆盖序列化及替换失败。

仅验证命令列出的本机 Python 测试，串行完成并记录真实退出码。测试数据使用独立临时路径。当前 `pytest` 可用解释器位于项目主检出，仅借用解释器。测试读取的是当前子工作区。遵照收敛稿的本机测试与禁止推送约束。已有受保护测试不改动，无授权的真实服务和真实数据不进入执行。写入仅限「单元」列内文件。

交回该单元的一笔本地提交、改动文件、验证结果、未决与实测偏差。总控负责集成和下一波放行。

## 查重记录

- 新增依赖：无
- 新增公共函数：无

复用被引用的现有入口。日期、状态及报告写法在现有业务边界内调整。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| REL-23 · 状态或报告持久化 | 复用共享 writer，保持原字节与权限语义 | 直接覆写目标导致半截文件 | 见上方唯一命令 |
| TEST-04 · 定点验证 | 本机串行、临时数据、保护现有断言 | 真素材验证或改断言抹掉回归 | 见上方唯一命令 |

## 固定规则

- 工作区主人是派你的会话 c3e71002-1207-4e55-9a02-7f4b2d8e0202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
