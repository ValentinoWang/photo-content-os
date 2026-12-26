<!-- drive-task-kind: unit -->

## 背景

仅离线代码与替身，不真跑、不调付费接口。

P2 安装态 Concat 恢复。执行边界以 `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md`、`~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md` 为准。证据和反例口径见 `~/Desktop/创业项目/内容创作/production-desk/agents-results/2026-12-12/backend-hotspots/report.md` 第三、四节。

## 单元

| 单元 | 文件（写集白名单） | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| H P2 安装态 Concat 恢复 | `~/Desktop/创业项目/内容创作/production-desk/scripts/bridge/openclaw_video_execution.py`、`~/Desktop/创业项目/内容创作/production-desk/scripts/media_ops/media_project_selection.py`、`~/Desktop/创业项目/内容创作/production-desk/tests/test_p1a_installed_concat_return.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/tests/test_backend_hotspots_concat_recovery.py` | `openclaw_video_execution.py` 368–387、`RefineRun` 499 起、Concat return 替身 76/194 起、安装 fixture 只读 | 依赖 A 的已锁 wheel 前置，按实际无 path 调用、心跳签名及租约恢复边界修正。 | `'~/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox' run "$PWD" -- /usr/bin/env P1A_AGENT_WHEEL="${P1A_AGENT_WHEEL:?设置开发机上的锁定 wheel 绝对路径}" P1A_AGENT_WHEEL_SHA256="${P1A_AGENT_WHEEL_SHA256:?设置独立核验的 wheel SHA-256}" /bin/bash -c '"$PWD/.venv/bin/python" "$PWD/scripts/quality/backend_hotspots_preflight.py" --profile installed && exec "$PWD/.venv/bin/python" -m pytest -q "$PWD/tests/test_backend_hotspots_concat_recovery.py" "$PWD/tests/test_p1a_installed_concat_return.py" "$PWD/tests/test_concat_backend.py"'` | 锁定真实 wheel 和相同项目版本，构建/打开各一次，异常恢复后只发布一份同摘要候选；B09 回归原样通过。 |

- 目标层：medium
- 基准 `~/Desktop/创业项目/内容创作/production-desk`。白名单映射到授权 worktree。总控从含上游补丁的验证 worktree 根执行，`$PWD` 为绝对路径。执行方交独立补丁和轻量语法检查；总控在开发机跑 pytest。旧断言和保护绑定冻结。
- 既有文件在白名单内时也只有本卡列出的实现/夹具改动；旧断言及覆盖条件冻结。白名单外共享文件、生产数据、真实素材和既有安装环境均无授权写入。使用临时素材、故障注入和替身服务，禁止真实付费调用、提交、推送、部署。

## 依赖与回执

- A → H 等待 installed 前置入口和锁定 wheel 来源提交、独立期望 SHA-256、开发机预检通过回执。

## 验收标准

- 先锁定实际 wheel，读取安装包签名和元数据。按源码确认的形状校准无 path 工具调用和设备心跳的测试替身，保留原断言及调用次数。现有 `test_p1a_installed_concat_return.py` 只允许测试替身的接口对齐与追加反例，允许动既有替身前先核对保护绑定；命中则用新测试文件，既有断言及其覆盖范围全部冻结。
- 把构建、真正打开、打开事实落盘、上传和发布分开。在锁内核验同一项目版本和同摘要，以原恢复记录作为续接依据；租约过期、重启、单次中断按既有能力重用候选，不重开工程。已有记录缺失、打开失败、摘要不符或版本漂移必须阻断。仅证实当前生产边界有缺陷时修改桥接或 RefineRun。
- 做缺 wheel、过期租约、设备重启、临时网络失败与版本漂移对照；每个有效生命周期构建一次、打开一次，完成后只发布同一份候选并核对摘要。把报告中 3 条配置错误和 5 条失败记录逐条归因对照。安装用实际经核验 wheel 的离线环境和本地合成工具替身，禁止真启动外部工具或改远端 agent。回归 B09 短段、跨切点字幕以及当前播放质量。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 设备恢复 | 区分无打开证据、错版和暂态网络错误，保留原记录。 | 租约恢复时直接重开或忽略心跳。 | 见上方验证命令 |
| TEST-04 安装态夹具 | 使用校验过的安装包和真实签名，配合合成任务。 | 直接 import 源码替代安装态。 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：未引入第三方依赖。复用 A 前置、现有 installed fixture、RefineRun 和真实安装包返回契约。

## 固定规则

- 工作区主人是派你的会话 01a26a08-e51f-7941-a9e4-b53c2680df46，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
