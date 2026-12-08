<!-- drive-task-kind: unit -->

## 背景

第 2 波收口（总控新增单元，起因：U09、U06 汇报）。共享原子写入器 `write_text_atomic/write_bytes_atomic/write_json_atomic/_write_content` 位于 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/media.py`，该模块顶层 `import yaml`，使第二波改用它的纯标准库脚本入口（如 `scripts/qa/*`、`scripts/tooling/sync_obsidian_docs.py`、`scripts/music_analysis/verify_runtime.py`）多了 PyYAML 运行依赖；另外默认 `random_temp=False` 用固定临时文件名，同一目标并发写有竞争。总控裁定见 03-收敛稿.md「总控裁定」第 4 条（替换后恢复原权限位、符号链接解析后对真实路径原子替换）。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U17 | 新建 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/atomic_write.py`；改 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/media.py`（只改原子写段落为转出）；改第二波已接入共享写入器的调用文件（用 `git -C <子工作区> grep -lE "write_(text|bytes|json)_atomic" -- scripts studio` 列全）；新建 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_atomic_write_leaf.py` | `scripts/media.py` 约 800–910 行原子写段落 | 1) 把 `_write_content` 与 `write_text_atomic/write_bytes_atomic/write_json_atomic` 原样迁到只依赖标准库的叶子模块 `scripts/atomic_write.py`；叶子模块默认使用同目录随机临时文件（`tempfile.mkstemp(dir=目标目录)`）+ flush + fsync + `os.replace` + 失败清理，目标已存在时替换后恢复原权限位，目标是符号链接时对解析后的真实路径原子替换；保留原有全部关键字参数（显式传 `random_temp=False` 仍按旧行为）。2) `scripts/media.py` 改为 `from scripts.atomic_write import ...`（按仓内现有 import 方式，保证 `scripts/media.py` 被以脚本和包两种方式导入都能用）并保留同名对象，`write_yaml_atomic` 留在 media.py 但调用叶子模块。3) 纯标准库入口脚本（不 import yaml 的那些）改为从叶子模块导入；其余调用方可保持从 media.py 导入。4) 新测试覆盖：叶子模块可在不安装 PyYAML 的解释器里导入（用 `python3 -I -c` 子进程 + 屏蔽 yaml 的方式断言）、权限保留、符号链接目标替换、替换失败旧文件不变且临时文件被清理、并发两次写不互相覆盖临时文件、`media.write_text_atomic is atomic_write.write_text_atomic`。 | `cd /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24 && PYTHONDONTWRITEBYTECODE=1 nice -n 10 /Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.venv/bin/python3 -m pytest -p no:cacheprovider /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_atomic_write_leaf.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_atomic_report_writers.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_video_workflow_atomic_receipts.py -q` | 验证命令全部退出 0；复跑探针 REL-23 非原子写在 evidence/ 以外为 0，ARCH-12 循环为 0；一笔本地提交 |

- 目标层：small / medium

## 查重记录

- 新增依赖：无
- 新增公共函数：`scripts.atomic_write`（叶子模块，承接已有符号，非新能力）

记录：查重结论写在本任务单「背景」节——复用 scripts/media.py 现有 `_write_content` 实现原样搬迁到叶子模块，仓内无其他纯标准库原子写工具（grep `os.replace` 已核）

## 固定规则

- 工作区主人是派你的会话 c3e71002-1207-4e55-9a02-7f4b2d8e0202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
