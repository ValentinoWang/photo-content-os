<!-- drive-task-kind: unit -->

## 背景

P0 Studio 响应写入和清单入口。执行边界以 `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md`、`~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md` 为准。证据和反例口径见 `~/Desktop/创业项目/内容创作/production-desk/agents-results/2026-12-12/backend-hotspots/report.md` 第三、四节。

## 单元

| 单元 | 文件（写集白名单） | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| B P0 Studio 响应写入和清单入口 | `~/Desktop/创业项目/内容创作/production-desk/studio/server.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/studio/inbox_manifest.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/tests/test_backend_hotspots_studio_transport.py` | `server.py` 481–514、695–753、1415/1445、1677–1716；清单解析依据 `scripts/intake/plan_inbox_batches.py` 217–226 | 先收口 HTTP 响应写入及断连，再交付规划、删除建议可共用的清单读取。B 独占 server.py。 | `'~/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox' run "$PWD" -- /bin/bash -c 'exec "$PWD/.venv/bin/python" -m pytest -q "$PWD/tests/test_backend_hotspots_studio_transport.py" "$PWD/tests/test_studio_review.py" "$PWD/tests/test_r226_api.py" "$PWD/tests/test_r226_jobs.py" "$PWD/tests/test_plan_inbox_batches.py"'` | 三类写点故障无二次响应且旧合同通过；清单读取接口可供 C 导入，脱敏诊断带上版本与原因。 |

- 目标层：medium
- 基准 `~/Desktop/创业项目/内容创作/production-desk`。白名单映射到授权 worktree。总控从含上游补丁的验证 worktree 根执行，`$PWD` 为绝对路径。执行方交独立补丁和轻量语法检查；总控在开发机跑 pytest。旧断言和保护绑定冻结。
- 既有文件在白名单内时也只有本卡列出的实现/夹具改动；旧断言及覆盖条件冻结。白名单外共享文件、生产数据、真实素材和既有安装环境均无授权写入。使用临时素材、故障注入和替身服务，禁止真实付费调用、提交、推送、部署。

## 依赖与回执

- 无产物依赖。

## 验收标准

- P0 先在每个请求重置发送状态，首次尝试最终响应头之前标记已开始。统一 `_send`、`_media`、`_roughcut_request` 写入，约束 Content-Length，并保持无效 Range、权限及业务 503 的既有路径。只从写 socket 边界识别断管或重置；打开文件、读取和短读分别诊断。流句柄可靠回收，半写后禁止错误处理器补发 JSON。保留请求关联、已写字节及取消阶段的可核验记录。
- 依次在内存 wfile 注入写头、首块、末块断连和源文件短读。统计每请求最多一次最终响应尝试；覆盖下个请求仍成功、206/416、后缀 Range、长度、认证和 503。用同环境合成请求检查句柄、线程和内存回到基线。
- 交付给 C 的 `studio.inbox_manifest.read_inbox_manifest(workspace)` 只承担受限路径解析、一次读盘/JSON 事实和原始字节 SHA-256。按绝对工作区约束解析，保留现有路径和合同码，区分确实缺件、损坏及读取失败。优先复用已有解析或校验逻辑；planner 仍做自身校验并使用相同字节摘要，删除建议仍走自身校验。现有确认删除流程及 400/404/409 意义保留。
- 带请求标识、允许的项目版本、原因码和耗时记录脱敏诊断；同项目同版本同原因才可折叠重复诊断，换版解除。每个请求仍生成本应有的拒绝，不给访问者额外文件线索。A、C、G 的写集外文件只读。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 传输和文件异常 | 只归类实际写入边界的断连，保留源文件错误。 | 短读被算作取消，或已发 206 又返回 400。 | 见上方验证命令 |
| TEST-04 合成回归 | 正反例覆盖三种写点、Range、权限和后续请求。 | 仅断言日志行数减少。 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：studio.inbox_manifest.read_inbox_manifest

记录：未引入第三方依赖。B01 三写点用同一有界响应路径，入箱和删除建议通过同一个清单读取边界。

## 固定规则

- 工作区主人是派你的会话 01a26a08-e51f-7941-a9e4-b53c2680df46，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
