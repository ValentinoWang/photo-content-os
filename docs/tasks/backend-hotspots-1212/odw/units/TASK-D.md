<!-- drive-task-kind: unit -->

## 背景

P1 选片运动聚合和精确抽帧。执行边界以 `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md`、`~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md` 为准。证据和反例口径见 `~/Desktop/创业项目/内容创作/production-desk/agents-results/2026-12-12/backend-hotspots/report.md` 第三、四节。

## 单元

| 单元 | 文件（写集白名单） | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| D P1 选片运动聚合和精确抽帧 | `~/Desktop/创业项目/内容创作/production-desk/scripts/pipeline/select_shots.py`、`~/Desktop/创业项目/内容创作/production-desk/scripts/pipeline/shot_quality.py`、`~/Desktop/创业项目/内容创作/production-desk/scripts/pipeline/shot_previews.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/tests/test_backend_hotspots_shot_selection.py` | `select_shots.py` 218–268、474–541、616 起，`shot_quality.py` 28–38、56 起和 `shot_previews.py` 14 起 | 先采集各段成本，再优化可证明等价的区间聚合和解码请求。 | `'~/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox' run "$PWD" -- /bin/bash -c 'exec "$PWD/.venv/bin/python" -m pytest -q "$PWD/tests/test_backend_hotspots_shot_selection.py" "$PWD/tests/test_shot_selection_a2.py"'` | 严格开边界、并列顺序与全阶段候选对拍一致，四规模点的作用段斜率与计数入证据。 |

- 目标层：medium
- 基准 `~/Desktop/创业项目/内容创作/production-desk`。白名单映射到授权 worktree。总控从含上游补丁的验证 worktree 根执行，`$PWD` 为绝对路径。执行方交独立补丁和轻量语法检查；总控在开发机跑 pytest。旧断言和保护绑定冻结。
- 既有文件在白名单内时也只有本卡列出的实现/夹具改动；旧断言及覆盖条件冻结。白名单外共享文件、生产数据、真实素材和既有安装环境均无授权写入。使用临时素材、故障注入和替身服务，禁止真实付费调用、提交、推送、部署。

## 依赖与回执

- 无产物依赖。

## 验收标准

- 对 collect_video、read_frame、motion_series、call_model、generate_previews 分段。按现有 strict `start < time < end` 做单调非重叠区间的双指针。重叠用同序二分切片；乱序、异常时间或无法保真时走原聚合。保留 statistics.mean 及首次最大样本规则，不改变一次归并后候选次序。
- 仅来源版本、精确时间点、全部解码参数相同才合并；稀疏地址保持准确 seek，单帧失败仍落到原镜头并有负例。别线的 URL 展示和衍生物策略不写。
- 保留已有模型续跑、完整候选和跨页 hooks 校验。只有已验证回答、同输入字节、模型、供应商、完整提示词、允许编号集及相同阶段能证明等价才允许复用；否则记录对照而保留原调用。全过程用离线替身。
- 合成 123 视频区间、5 照片、374 帧同量级，按 1/2/4/8 倍放大区间和样本。冻结输入与工况，逐时间戳比帧摘要、均值、峰值与并列顺序、标记、候选及 hooks。记录复杂度斜率、冷暖进程数、实际解码帧和字节与完整流程耗时。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| TEST-04 预算夹具 | 按项目规模与输入类型组合造数据，覆盖有序、重叠、乱序、严格边界和并列峰值。 | 通过删候选或改输出减轻负载。 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：未引入第三方依赖。复用 read_frame 与现有选择和校验入口，无新增对外符号。

## 固定规则

- 工作区主人是派你的会话 01a26a08-e51f-7941-a9e4-b53c2680df46，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
