<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U07 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/editors/otio_kdenlive.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/editors/chatcut_handoff.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/editors/concat_adapter.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/editors/kdenlive_readback.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/editors/kdenlive_render.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/editors/openchatcut_adapter.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/editors/openfilm_adapter.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/edit_backends/handoff_pack.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_wave2_editor_atomic_logs.py`（新建） | 本单元命中清单 | 迁移短产物和子进程流日志，保留交接与退出回收协议 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_wave2_editor_atomic_logs.py,test_edit_handoff_pack.py,test_otio_kdenlive_backend.py,test_r227_kdenlive.py,test_ps4_kdenlive_readback.py,test_concat_backend.py,test_pipeline_backends.py,test_openfilm_adapter.py,test_edit_tools_runtime.py,test_edit_backend_interface.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U07.json scripts/edit_backends/editors/otio_kdenlive.py scripts/edit_backends/editors/chatcut_handoff.py scripts/edit_backends/editors/concat_adapter.py scripts/edit_backends/editors/kdenlive_readback.py scripts/edit_backends/editors/kdenlive_render.py scripts/edit_backends/editors/openchatcut_adapter.py scripts/edit_backends/editors/openfilm_adapter.py scripts/edit_backends/handoff_pack.py tests/test_wave2_editor_atomic_logs.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 短产物可重放，正常与失败的子进程诊断可取，长驻日志遵循 D1 和原退出回收流程，23 处命中归零。 |

- 目标层：small / medium

## 命中清单

23 处。下列路径与单元表中的绝对路径对应，编号后是起点行号。

- `scripts/edit_backends/editors/otio_kdenlive.py` · `ARCH-15` `176`；`REL-23` `120`、`579`、`935`
- `scripts/edit_backends/editors/chatcut_handoff.py` · `REL-23` `55`
- `scripts/edit_backends/editors/concat_adapter.py` · `REL-23` `123`
- `scripts/edit_backends/editors/kdenlive_readback.py` · `REL-23` `372`
- `scripts/edit_backends/editors/kdenlive_render.py` · `REL-23` `136`、`217`、`331`
- `scripts/edit_backends/editors/openchatcut_adapter.py` · `REL-23` `192`、`217`、`593`、`818`、`861`
- `scripts/edit_backends/editors/openfilm_adapter.py` · `REL-23` `157`、`300`、`308`、`504`
- `scripts/edit_backends/handoff_pack.py` · `REL-23` `491`、`582`、`606`、`636`

## 实施要求

- 保持交接包 CSV、SRT、OTIO/MLT、OpenFilm 工程、OpenChatCut subtitle 和时间线的精确格式、已存在产物路径、失败出口与临时文件约定。OTIO is_raw360 删除前查调用闭包和 value 关键字签名，内联时沿用 is_raw360_path 既有精确后缀及整词规则。
- Kdenlive 两个 melt.log、OpenFilm 一次性子进程和 OpenChatCut 单次 job 用磁盘流保存 stdout/stderr，按进程退出或已处理超时发布日志。保留失败日志、超时和启动失败的原结果，使诊断异常不替换已知主错误。
- OpenChatCut refine-server.log/refine-browser.log 和 OpenFilm openfilm-refine.log 的文件描述符会由子进程持有。按总控裁定的 D1 方案把日志暂存寿命绑定进程和会话，关闭/失败回收后再发布并支持原 evidence 收集。活跃开始、失败/超时、关闭后、证据复制及上次完整日志分别用进程替身验证。禁止在 spawn 返回时假定写入已结束。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_wave2_editor_atomic_logs.py`
- 只读 `test_edit_handoff_pack.py`、`test_otio_kdenlive_backend.py`、`test_r227_kdenlive.py`、`test_ps4_kdenlive_readback.py`、`test_concat_backend.py`、`test_pipeline_backends.py`、`test_openfilm_adapter.py`、`test_edit_tools_runtime.py`、`test_edit_backend_interface.py`

## 验收标准与完成条件

- 短产物可重放，正常与失败的子进程诊断可取，长驻日志遵循 D1 和原退出回收流程，23 处命中归零。
- 前台执行表中命令，测试通过且范围命中 0。起点已有失败须附同环境及相同选择器的 f0209ef 复现和范围探针。
- 文件只改上表，使用合成夹具，不调付费接口、不跑本机测试、不 push。验证后只在子工作区提交一笔，交提交号、真实退出码、探针输出和异常取舍。

## 依赖

U02 的共享入口提交已合入本子工作区起点。按 [接口表](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md) 选用入口，禁止复制原子写实现。

## 把关约定

派发以 [要总控定](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/要总控定.md) 的 D1 决议为准。

## 查重记录

- 新增依赖：无
- 新增公共函数：无
记录：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| REL-23 子进程日志发布 | 等已回收写入者再发布并保留失败日志 | 启动后立刻改名使最终文件继续被写 | 单元表 |
| TEST-04 回归数据 | 覆盖实际字段与失败分支，只用夹具 | 只构造一路成功 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。

## 总控裁定（把关追加）

见同目录 `要总控定.md`「总控裁定」节 D1/D2/D3，按其执行；与本任务单冲突时以裁定为准。
