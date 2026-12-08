<!-- drive-task-kind: unit -->

## 背景

第 7 步盲审（`odw/06-审阅意见.md`）打回 1 条，总控已在远端复现。`scripts/direct_video/recipe_library.py:17` 由 U07 改成了 `from ..media import write_json_atomic`。Studio 运行时把 `scripts/` 放进 `sys.path` 后执行 `from direct_video import recipe_library`（见 `studio/direct/recipes.py:4`），这时 `__package__ == "direct_video"`，`..` 越过了顶层包，抛出 `ImportError: attempted relative import beyond top-level package`。配方目录接口和生成流程因此不可用。远端 `tests/test_r276_direct_video.py tests/test_openmotion_previews.py` 在任务分支 HEAD 上有 11 项失败，其中包括配方选择器的测试。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U18 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/direct_video/recipe_library.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_scripts_import_modes.py`（新建） | `recipe_library.py:16-17` 的 `if __package__:` 分支；另外，本波新增的 `from ..` 相对导入里，同样会越过顶层包的其他 `scripts/**` 文件也在授权范围内 | 改用共享叶子模块 `scripts/atomic_write.py` 的 `write_json_atomic`，导入方式要同时支持三种情况：`scripts.direct_video`（包导入）、`direct_video`（scripts 在 sys.path 上）、脚本直接运行。参照仓内现有写法，例如 `direct_video/generate.py` 的 `from direct_video.media import …`，以及 `scripts/media.py` 导入 `atomic_write` 的方式。不改写入语义。同时用 `git -C <子工作区> diff 40df096..HEAD -- scripts \| grep -n '^+.*from \.\.'` 列出本波新增的全部 `..` 导入，逐个判断在「scripts 在 sys.path 上、以子包名导入」时会不会越界，会越界的一并按同样方式修好。新增测试用子进程，分别以 `sys.path=[scripts]`、`import direct_video.recipe_library` 和包路径两种方式导入每个被修的模块，断言都能成功。 | `bash /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/agents-results/tmp/2026-12-07-extreme-ratchet-odw/bin/rtest.sh /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24 photo /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_r276_direct_video.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_openmotion_previews.py /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_scripts_import_modes.py -q` | 远端两组测试的失败集合不比基线 `40df096` 多（openmotion 配方选择器相关项必须转绿）；新测试通过；一笔本地提交 |

- 目标层：small

## 验证

本机严禁跑任何 pytest、unittest、node 测试或构建（硬红线）。测试一律在远端跑：

1. 改前先在子工作区当前 HEAD 跑一次，记下失败名单：`bash /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/agents-results/tmp/2026-12-07-extreme-ratchet-odw/bin/rtest.sh <子工作区> photo tests/test_r276_direct_video.py tests/test_openmotion_previews.py -q`
2. 改后再跑同一命令，外加新测试文件。改后失败集合必须是改前的真子集，并说明剩余失败为何与本问题无关（例如远端 ffmpeg 缺 lavfi 或 `-preset`）。
3. 探针：`bash /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/agents-results/tmp/2026-12-07-extreme-ratchet-odw/bin/rprobe.sh <子工作区> /tmp/xr24-u18.json`。确认 ARCH-12 循环仍为 0，REL-23 只剩 evidence/ 下 5 处，总数不超过基线文件 `quality/extreme-debt-baseline.json` 的 21；若有变化，写明原因。

## 查重记录

- 新增依赖：无
- 新增公共函数：无（复用 `scripts/atomic_write.py`）

记录：新测试文件 `tests/test_scripts_import_modes.py` 只做导入方式回归；`rg -l "import_modes|sys.path.*scripts" tests` 已核，仓内没有覆盖“scripts 在 sys.path 上用子包名导入”的现成测试可复用

## 固定规则

- 工作区主人是派你的会话 c3e71002-1207-4e55-9a02-7f4b2d8e0202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
- 本任务补充：不 push；提交钩子照常，禁止 --no-verify 和改 hooksPath；不修改 known_hosts；本机严禁跑任何测试或构建，测试只用 rtest.sh 在远端跑。
