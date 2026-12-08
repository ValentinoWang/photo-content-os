<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U01 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/studio/api_contract.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/studio/direct/job_schema.py`（新建）、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/studio/direct/style_contract.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_direct_job_schema_imports.py`（新建） | 环的两个方向与 Job schema | 新增叶子并在 API 原名导出，风格列表改用顶层叶子导入 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_direct_job_schema_imports.py,test_desktop_openapi_route_sync.py,test_full_checklist_acceptance.py,test_r276_direct_api.py,test_r278_style_base.py,test_r282_handoff.py,test_r283_style_library.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U01.json studio/api_contract.py studio/direct/job_schema.py studio/direct/style_contract.py tests/test_direct_job_schema_imports.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 三种导入路径都能构建相同的 OpenAPI，旧调用仍能按原名获取 _direct_job_schema，ARCH-12 在负责文件归零。 |

- 目标层：small / medium

## 命中清单

1 处。下列路径与单元表中的绝对路径对应，编号后是起点行号。

- `studio/api_contract.py` · `ARCH-12` `9`

## 实施要求

- 原样迁移 studio/api_contract.py:146–199 的 _direct_job_schema。叶子从 studio.constants 直接取 SHOT_PROPERTIES、COLUMN_FIELDS、SHORT_FIELDS、HANDOFF_REF，保持现有常量对象和属性顺序。核对 constants 只处在下游。API 原名重新导出，style_contract.py:85 移除局部 import 并从叶子顶层导入。
- 保留 studio 包导入、现有 if __package__ 分支及仓库支持的顶层脚本环境。新增隔离子进程回归，至少先导入 style_contract、先导入 api_contract 各一次，并覆盖 Python 从 Studio 目录按顶层名加载和导出 CLI 的原有 PYTHONPATH；测试实际调 build_openapi 而且走到 getDirectStyles。
- 比对已签入 OpenAPI 与新生成结果，至少断言 DirectJob、DirectStyleDraft 和 getDirectStyles 全对象相同，以及 route inventory 一致。现有导出文件无需更新。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_direct_job_schema_imports.py`
- 只读 `test_desktop_openapi_route_sync.py`、`test_full_checklist_acceptance.py`、`test_r276_direct_api.py`、`test_r278_style_base.py`、`test_r282_handoff.py`、`test_r283_style_library.py`

## 验收标准与完成条件

- 三种导入路径都能构建相同的 OpenAPI，旧调用仍能按原名获取 _direct_job_schema，ARCH-12 在负责文件归零。
- 前台执行表中命令，测试通过且范围命中 0。起点已有失败须附同环境及相同选择器的 f0209ef 复现和范围探针。
- 文件只改上表，使用合成夹具，不调付费接口、不跑本机测试、不 push。验证后只在子工作区提交一笔，交提交号、真实退出码、探针输出和异常取舍。

## 查重记录

- 新增依赖：无
- 新增公共函数：无（迁移既有 _direct_job_schema）
记录：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| 契约与导入可用性 | 保持旧导出和生成的 schema | 叶子经由风格契约回指 API | 单元表 |
| TEST-04 回归数据 | 覆盖实际字段与失败分支，只用夹具 | 只构造一路成功 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
