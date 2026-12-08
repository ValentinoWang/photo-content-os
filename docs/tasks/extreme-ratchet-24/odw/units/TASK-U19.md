<!-- drive-task-kind: unit -->

## 背景

总控收尾时在远端对比了全量测试的失败集合：任务分支 HEAD `f11dbfb` 后续提交，对比基线 `e44101e`。新增 1 项失败：`tests/test_queue_identity.py::QueueIdentityRegressionTests::test_queue_json_writers_match_original_bytes_and_failures`。

原因：U17 的提交 `b0214c9` 把原子写从 `scripts/media.py` 抽到叶子模块 `scripts/atomic_write.py`。这本该是只搬家、不改语义的重构，但顺带改了行为：

1. `write_json_atomic` 和 `_write_content` 的默认值从 `random_temp=False, fsync=False, cleanup='never'` 改成了 `True, True, 'error'`；
2. 新增 `if atomic and path.is_symlink(): path = path.resolve()`，写入改为跟随软链接；
3. 新增把旧文件权限位复制给临时文件（`existing_mode` 和 `os.chmod`）；
4. `random_temp` 的判断多了 `and temp_path is None`。

所有沿用默认值的调用方（例如 `scripts/bridge/enqueue_openclaw_queue_job.py:88` 和 `scripts/bridge/process_openclaw_queue.py:152` 的 `atomic_write_json`）在序列化失败时，不再留下 `.queue.json.tmp`，临时文件名也变成了随机名，与原写法的字节和失败行为不再一致。基线版本见 `git show e44101e:scripts/media.py` 第 790–870 行左右。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U19 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/atomic_write.py`；另外，本波（`e44101e..HEAD`）改成调用 `atomic_write` 或 `media` 原子写的 `scripts/**` 调用方，仅在需要显式传参保留原行为时才改；`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_atomic_write_leaf.py` | `atomic_write.py` 的 `write_json_atomic`、`_write_content` 签名默认值与主体 | 把 `atomic_write.py` 里 `write_json_atomic`、`_write_content`、`write_text_atomic`、`write_bytes_atomic` 的默认值和语义恢复成与基线 `e44101e:scripts/media.py` 完全一致：默认值改回 `random_temp=False, fsync=False, cleanup='never'`，去掉跟随软链接、复制权限位，以及 `temp_path is None` 这一附加条件。接着用 `git -C <子工作区> diff e44101e..HEAD -- scripts` 列出本波所有改成调用共享原子写的地方，逐个对照该调用方在基线上的原写法（本地函数或 `media` 版本）。凡是原写法本来就用随机临时名、fsync、出错清理、跟随软链接或保留权限位的，就在调用处显式传参或包一层保留原行为。不能为了一个调用方去改共享默认值。`tests/test_atomic_write_leaf.py` 里断言新默认值的用例改成断言基线默认值，并新增一条用例，断言默认参数下序列化失败会留下 `.name.tmp`，与基线一致。 | `bash /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/agents-results/tmp/2026-12-07-extreme-ratchet-odw/bin/rtest.sh /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24 photo /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_queue_identity.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_atomic_write_leaf.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_scripts_import_modes.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_enqueue_openclaw_queue_job.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_openclaw_queue.py -q` | `test_queue_identity.py` 全过；其余文件的失败集合不比改前多；对每个被审查的调用方，汇报里各写一行：基线写法 → 现在的写法 → 是否显式传参；探针 ARCH-12 仍为 0，总数不超过基线文件的 21；一笔本地提交 |

- 目标层：small

## 验证

本机严禁跑任何 pytest、unittest、node 测试或构建（硬红线）。测试一律在远端跑：

1. 改前先在子工作区当前 HEAD 上跑一次验证命令，命令里的任务根路径换成子工作区，记下失败名单。
2. 改后跑同一条命令。改后的失败集合必须是改前的子集，并且 `test_queue_identity.py` 要转绿。
3. 探针：`bash /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/agents-results/tmp/2026-12-07-extreme-ratchet-odw/bin/rprobe.sh <子工作区> /tmp/xr24-u19.json`。确认 ARCH-12 仍为 0，总数不超过 `quality/extreme-debt-baseline.json` 的 21。如果数字有变化，写明原因。

## 查重记录

- 新增依赖：无
- 新增公共函数：无（只恢复 `scripts/atomic_write.py` 已有函数的基线语义）

记录：`rg -n "def write_json_atomic|def _write_content" scripts` 已核，共享实现只有 `scripts/atomic_write.py` 一份，`scripts/media.py` 从它重新导出

## 固定规则

- 工作区主人是派你的会话 c3e71002-1207-4e55-9a02-7f4b2d8e0202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
- 本任务补充：不 push；提交钩子照常，禁止 --no-verify 和改 hooksPath；不修改 known_hosts；本机严禁跑任何测试或构建，测试只用 rtest.sh 在远端跑。
