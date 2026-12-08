<!-- drive-task-kind: unit -->

## 背景

照片仓盲审（`odw/06-审阅意见.md` 第 1 条）打回，加上全量复跑发现的一处回退，由本单修。起点为任务分支当前 HEAD（U01–U09 已合）。

问题 1（盲审）：U07 按裁定 D1 改的长驻编辑器日志（先写 `<日志名>.<uuid>.tmp`，在 finally 里 `os.replace` 发布）直接对原路径 `os.replace`：没有解析符号链接，也没有保留已有文件的权限位。复现：预先把 `refine-server.log` 做成指向 0600 真实日志的符号链接，启动再关闭 OpenChatCut 会话后，链接被普通文件替换、真实日志没更新，新文件权限按 umask 创建（可能放宽读取权限）；普通已有日志也会丢原权限。位置：

- `scripts/edit_backends/editors/openchatcut_adapter.py` 约 224、837 行
- `scripts/edit_backends/editors/openfilm_adapter.py` 约 163、524 行
- `scripts/edit_backends/editors/kdenlive_render.py` 约 334 行
- `scripts/edit_backends/editors/kdenlive_readback.py` 约 375 行

同类扫一遍：`studio/video_workflow.py:28`、`scripts/video_tools/video_candidate.py:33`、`scripts/video_tools/video_subtitles.py:35`、`scripts/direct_video/recipe_library.py:87` 也是自写 uuid 暂存再 `os.replace`，逐个核对是否同样丢符号链接和权限；有就一起修，没有就在汇报里写明依据。

改法：在 `scripts/atomic_write.py` **新增**一个日志发布用的上下文管理器（名字以 `atomic_write` 开头，例如 `atomic_write_log_stream(path)`），语义：先 `Path(path).resolve()` 得到真实目标；读已有目标的权限位（不存在为 None）；在真实目标同目录用 `O_EXCL` 建暂存（名字含 tmp）；yield 文件句柄；无论正常结束还是出错都在 finally 里先 `fchmod` 回原权限（有的话）再 `os.replace` 到真实目标（D1：失败时日志也要发布，便于排查）；只有在已有异常时才吞掉发布阶段的 `OSError`，否则抛出。六处日志改为调用它，删掉各自的本地实现。**不改** `atomic_write.py` 里任何已有函数的签名、默认参数与行为（Wave-1 U17 教训）。可以参考同文件 `atomic_write_stream` 的 resolve 和权限处理写法。

问题 2（回退）：U07 删掉了 `scripts/edit_backends/handoff_pack.py` 的 `write_handoff_note` 里 `项目：` 那一行行尾的两个空格（Markdown 硬换行），导致 `tests/test_r227_captions.py::test_captioned_media_first_outputs_are_byte_frozen` 失败。恢复这两个空格，输出字节与起点 f0209ef 一致（用 `git show f0209ef:scripts/edit_backends/handoff_pack.py` 对照）。

新增回归测试新文件 `tests/test_wave2_log_publish_links_modes.py`：覆盖目标是符号链接时发布到链接指向的真实文件、链接保留；已有 0600 文件发布后权限仍为 0600；出错时日志仍发布。不改已有测试。

不做：不改路由、CLI 参数、日志文件名与位置；不新增依赖。本机零测试，测试一律 rtest.sh 远端跑。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U10 | `scripts/atomic_write.py`、`scripts/edit_backends/editors/openchatcut_adapter.py`、`scripts/edit_backends/editors/openfilm_adapter.py`、`scripts/edit_backends/editors/kdenlive_render.py`、`scripts/edit_backends/editors/kdenlive_readback.py`、`scripts/edit_backends/handoff_pack.py`、`studio/video_workflow.py`、`scripts/video_tools/video_candidate.py`、`scripts/video_tools/video_subtitles.py`、`scripts/direct_video/recipe_library.py`、`tests/test_wave2_log_publish_links_modes.py`（新建） | 背景所列行 | 新增日志发布上下文管理器并替换六处本地实现；恢复行尾两个空格 | `/usr/bin/env python3 -c 'import json, shlex, subprocess, sys; units=json.load(open(sys.argv[1]))["units"]; command=next(unit["verify"] for unit in units if unit["id"]==sys.argv[2]); raise SystemExit(subprocess.run(shlex.split(command)).returncode)' /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/units.json U10` | 远端测试通过（已在起点失败的字体类字幕用例除外，需附起点复现）；范围内探针命中 0；交付一笔提交 |

- 目标层：small, medium

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-14 持久化写入 | 同目录暂存、同步、原子替换、清理，保留权限，跟随符号链接 | 发布时把符号链接换成普通文件、权限按 umask 重建 | 见唯一验证命令 |
| DEL-25 删除前查闭包 | 删本地实现前查全部调用方 | 删掉仍被其它模块按名引用的内部函数 | 见唯一验证命令 |
| TEST-01 验证范围 | 远端跑本单元回归与权威探针，已有失败附起点复现 | 把零覆盖、缺文件或单跑退出码当作完成 | 见唯一验证命令 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
