<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U02 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/atomic_write.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_atomic_write_leaf.py` | 只追加共享入口 | 在共享叶子追加文本、字节和流式入口并补故障回归 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_atomic_write_leaf.py,test_atomic_report_writers.py,test_media_common_io.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U02.json scripts/atomic_write.py tests/test_atomic_write_leaf.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 新入口真实原子发布且与旧默认并存；链接、权限、失败清理和并发回归通过，新叶子零探针命中。 |

- 目标层：small / medium

## 命中清单

- 权威快照中无本单元命中。入口变更位置为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/atomic_write.py:14` 及同文件末尾。

## 实施要求

- 仅追加 atomic_write_text、atomic_write_bytes、atomic_write_stream 及必要的私有实现。旧 write_json_atomic、write_text_atomic、write_bytes_atomic、_write_content 的签名、默认值和行为逐项原样保留。参照接口表，将新入口与旧默认语义完全隔开。
- 同目录排他暂存，flush 与 fsync 后 os.replace。已有目的地沿用 stat.S_IMODE 权限，对符号链接替换解析后的真实目标并保留链接。新建路径沿用原 open 的有效权限，避免为取 umask 改变进程全局状态；缺父目录仍由调用者按旧行为创建。异常保留旧目标、清理本次暂存且保留原故障原因。
- 覆盖普通文件、链接及悬空链接、已有权限和新建权限、UTF-8/显式 newline、二进制分块、并发和 writer/fsync/replace 失败。旧测试中默认替换符号链接本身、固定 .tmp 失败保留、隔离导入均继续通过。固定对外暂存名由调用方按原协议管理。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_atomic_write_leaf.py`
- 只读 `test_atomic_report_writers.py`、`test_media_common_io.py`

## 验收标准与完成条件

- 新入口真实原子发布且与旧默认并存；链接、权限、失败清理和并发回归通过，新叶子零探针命中。
- 前台执行表中命令，测试通过且范围命中 0。起点已有失败须附同环境及相同选择器的 f0209ef 复现和范围探针。
- 文件只改上表，使用合成夹具，不调付费接口、不跑本机测试、不 push。验证后只在子工作区提交一笔，交提交号、真实退出码、探针输出和异常取舍。

## 查重记录

- 新增依赖：无
- 新增公共函数：atomic_write_text、atomic_write_bytes、atomic_write_stream
记录：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| REL-23 原子覆写 | 同目录暂存、刷盘、替换，保持旧入口默认 | 改旧权限、链接或 .tmp 默认 | 单元表 |
| TEST-04 回归数据 | 覆盖实际字段与失败分支，只用夹具 | 只构造一路成功 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
