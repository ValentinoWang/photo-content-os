<!-- drive-task-kind: unit -->

## 背景

P1 直出写稿通道隔离与重定时观测。执行边界以 `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md`、`~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md` 为准。证据和反例口径见 `~/Desktop/创业项目/内容创作/production-desk/agents-results/2026-12-12/backend-hotspots/report.md` 第三、四节。

## 单元

| 单元 | 文件（写集白名单） | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| E P1 直出写稿通道隔离与重定时观测 | `~/Desktop/创业项目/内容创作/production-desk/scripts/llm.py`、`~/Desktop/创业项目/内容创作/production-desk/scripts/direct_video/generate.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/tests/test_backend_hotspots_direct_dispatch.py` | `llm.py` 491–547，`generate.py` 232–239、458–471、497–529、660–666、761–818 | 两批共用有界派发。结构化报告通道不可用，记录重定时实际输入和调用计数给 F。 | `'~/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox' run "$PWD" -- /bin/bash -c 'exec "$PWD/.venv/bin/python" -m pytest -q "$PWD/tests/test_backend_hotspots_direct_dispatch.py" "$PWD/tests/test_r276_direct_video.py" "$PWD/tests/test_r277_revisions.py" "$PWD/tests/test_r278_style_base.py"'` | 固定时钟故障、半开、重启续跑和单镜失败隔离通过；回执足以让 F 复核最终时钟取值。 |

- 目标层：medium
- 基准 `~/Desktop/创业项目/内容创作/production-desk`。白名单映射到授权 worktree。总控从含上游补丁的验证 worktree 根执行，`$PWD` 为绝对路径。执行方交独立补丁和轻量语法检查；总控在开发机跑 pytest。旧断言和保护绑定冻结。
- 既有文件在白名单内时也只有本卡列出的实现/夹具改动；旧断言及覆盖条件冻结。白名单外共享文件、生产数据、真实素材和既有安装环境均无授权写入。使用临时素材、故障注入和替身服务，禁止真实付费调用、提交、推送、部署。

## 依赖与回执

- 无产物依赖。

## 验收标准

- 仅把 CLI 缺失和确认无法启动等明确共享故障标成 `LLMStartupError`（`LLMError` 子类），保留旧消费者可捕获的父类和现有公开 `claude_cli_unavailable`。区分超时、内容错误和单镜 lint。按解析后的写稿通道限并发，初写与配音重排共用有界派发；首次明确故障停止补位，只允许已在途项收尾。不换供应商，不把其他通道或单镜故障误熔断。
- 单调时钟冷却，同通道单次半开；复用已有任务/镜头身份、失败码及成功版本以幂等续跑。未发起的镜头在现有合同允许状态明确标明，状态与持久化动作交错、进程重启都要覆盖。若现有状态无法表示，交总控确认，先保留内部计数且不得把未开始镜头算成功。
- 固定 worker 数为 1 和多 worker，注入首次启动失效、在途成功、半开仍失败、重启后成功、单镜 lint、超时。对账发起、完成、在途、阻塞和恢复；成功镜不重发，复验样稿、改稿、直出版本和必要的定时写稿。
- 交付 F 的回执为重定时到 `LocalMedia.render(root, shot)` 的可核验调用口径，包括最终帧数、画幅、配音时钟来源、写稿/排队/渲染/重定时/合成阶段计数与同输入基线。保留现有 shot shape 和等待时限，数据无法证明等价时明确交 F 走重算。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 外部服务失败 | 确实不可用、超时和内容错误分流，保留原原因。 | 输出包含 required 就熔断。 | 见上方验证命令 |
| TEST-04 故障夹具 | 注入单 worker、并发在途、半开失败和重启恢复。 | 只测启动前 fail fast。 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：LLMStartupError（LLMError 子类）

记录：未引入第三方依赖。复用 LLMError、现有 Generator 并发上限、持久状态和 render 接缝；新增子类仅供明确的启动故障。

## 固定规则

- 工作区主人是派你的会话 01a26a08-e51f-7941-a9e4-b53c2680df46，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
