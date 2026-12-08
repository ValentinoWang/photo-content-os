<!-- drive-task-kind: unit -->

## 背景

照片仓收尾封存（总控补单，2026-12-07）。U01–U10 已全部合入任务分支；总控已在远端核实：权威探针全仓 total 0、不可读 0；终态全量测试对比起点 f0209ef 新增失败 0（11 条字幕/MLT/Kdenlive/HEIC 用例在起点和终态串行复跑结果一致，属环境问题）。

本单只做一件事：用权威 `extreme_harness.py` 在**带真实提交历史的冻结副本**上封存 19 键债务基线，并证明棘轮检查通过。现有 `quality/extreme-debt-baseline.json` 只有 5 个键、totalDebt 21，是旧格式，整份由 ratchet-init 生成的新文件覆盖。

步骤（脚本已写好，只做 git bundle、远端克隆和拷贝，本机不跑测试或探针）：

1. `bash /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/seal.sh <子工作区> photo-content-os f0209ef init`：输出须为 `keys 19 totalDebt 0`，生成的 `quality/extreme-debt-baseline.json` 拷回子工作区。键数不是 19 或 totalDebt 不是 0 就停下交回，附输出。
2. 只提交这一个文件（一笔提交，提交钩子照常）。
3. `bash .../seal.sh <子工作区> photo-content-os f0209ef check`：`ratchet-check rc=0`，`check-diff blocking_count 0`，`check-diff rc=0`，脚本退出 0。
4. 汇报两次脚本的完整输出尾部、提交 SHA、基线文件的 `debtCounts` 键名列表。

不做：不改任何源码、测试和其它文件；不手写或手改基线 JSON；不 push。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U11 | `quality/extreme-debt-baseline.json` | 整份 | 由远端冻结副本上的 ratchet-init 生成后拷回并提交 | `/usr/bin/env python3 -c 'import json, shlex, subprocess, sys; units=json.load(open(sys.argv[1]))["units"]; command=next(unit["verify"] for unit in units if unit["id"]==sys.argv[2]); raise SystemExit(subprocess.run(shlex.split(command)).returncode)' /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/units.json U11` | 基线 19 键、totalDebt 0；ratchet-check 退出 0；check-diff blocking_count 0；一笔提交 |

- 目标层：small

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
