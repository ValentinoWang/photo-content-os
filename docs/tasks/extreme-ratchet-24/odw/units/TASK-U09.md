<!-- drive-task-kind: unit -->

## 背景

第 2 波。将本地巡检、报告与同步清单改为原子写。范围由 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/03-收敛稿.md` 与 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/probe-findings-by-wave.md` 决定，跨单元约定见 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/units/接口表.md`。收到总控分配的子工作区后，在该子工作区仓根开始。表内绝对路径用于定位父工作区的源码，实际写入其在授权子工作区的对应文件；验证命令从当前子工作区解析绝对路径。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U09 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/music_analysis/verify_runtime.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/capture_nfd_gallery.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/check_r223_design.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/compare_r220_screenshots.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/measure_r227_real_audio.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/r275_screenshot_bundle.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/tooling/sync_obsidian_docs.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_atomic_report_writers.py`（新建） | REL-23×11；verify_runtime.py 98–99；capture_nfd_gallery.py 874,878；check_r223_design.py 50；compare_r220_screenshots.py 51–52,78；measure_r227_real_audio.py 266；r275_screenshot_bundle.py 74；sync_obsidian_docs.py 32 | 一次性报告复用现有原子写入选项。保持生成位置、序列化及内部脚本入口。用临时输出和 subprocess/服务替身覆盖代表性生成器，故障注入覆盖一次实际调用。仓内现有 evidence 路径只作代码事实定位。 | `/bin/bash -c 'unit_root=$(git rev-parse --show-toplevel) && cd "$unit_root" && PYTHONDONTWRITEBYTECODE=1 HARNESS_TEST_LOCAL_REASON=photo-extreme-ratchet-24 /usr/bin/nice -n 10 '"'"'/Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.venv/bin/python3'"'"' -m pytest "$unit_root/tests/test_atomic_report_writers.py" "$unit_root/tests/test_capture_nfd_gallery.py" "$unit_root/tests/test_r223_music_analysis_runtime.py" "$unit_root/tests/test_obsidian_doc_sync.py" -q'` | 11 个写点全部启用原子写。报告 UTF-8、原换行、退出码和文件名一致；写失败时已有目标保留，失败安全可见；验证不连接服务、不拍图、不读写历史证据库或真实 Obsidian。 |

- 目标层：small / medium

## 验收标准

11 个写点全部启用原子写。报告 UTF-8、原换行、退出码和文件名一致；写失败时已有目标保留，失败安全可见；验证不连接服务、不拍图、不读写历史证据库或真实 Obsidian。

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
