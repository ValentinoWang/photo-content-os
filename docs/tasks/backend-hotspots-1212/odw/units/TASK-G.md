<!-- drive-task-kind: unit -->

## 背景

P2 粗剪模式与坏数据隔离。执行边界以 `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md`、`~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md` 为准。证据和反例口径见 `~/Desktop/创业项目/内容创作/production-desk/agents-results/2026-12-12/backend-hotspots/report.md` 第三、四节。

## 单元

| 单元 | 文件（写集白名单） | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| G P2 粗剪模式与坏数据隔离 | `~/Desktop/创业项目/内容创作/production-desk/studio/roughcut/store.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/tests/test_backend_hotspots_roughcut_contract.py` | `store.py` 53–66、227–284，`schemas/roughcut-api.schema.json` 375、591 只读 | 构造时预检所用模式和引用，区分内部契约、实例失败和文件失败。 | `'~/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox' run "$PWD" -- /bin/bash -c 'exec "$PWD/.venv/bin/python" -m pytest -q "$PWD/tests/test_backend_hotspots_roughcut_contract.py" "$PWD/tests/test_r226_api.py" "$PWD/tests/test_r226_jobs.py" "$PWD/tests/test_r226_planner.py"'` | 三类反例互斥，每个坏版本一次根因诊断，失败的校验器不进入正常缓存，读入数据不被改写。 |

- 目标层：medium
- 基准 `~/Desktop/创业项目/内容创作/production-desk`。白名单映射到授权 worktree。总控从含上游补丁的验证 worktree 根执行，`$PWD` 为绝对路径。执行方交独立补丁和轻量语法检查；总控在开发机跑 pytest。旧断言和保护绑定冻结。
- 既有文件在白名单内时也只有本卡列出的实现/夹具改动；旧断言及覆盖条件冻结。白名单外共享文件、生产数据、真实素材和既有安装环境均无授权写入。使用临时素材、故障注入和替身服务，禁止真实付费调用、提交、推送、部署。

## 依赖与回执

- 无产物依赖。

## 验收标准

- 在创建校验器时用 `check_schema` 加实际使用引用及目标的检查，按模式版本、文件和名称缓存成功构造结果。防止竞争时重复根因诊断。异常记录限脱敏内部模式位置、错误类别和 cause；保留数据读取、引用及权限路径。
- 给模式坏、实例坏、文件截断/不可读各自注入反例，包含缺失引用和同版本并发。未授权前保留公开 503 的现有映射，只在内部区分模式错误；若总控批准并核对命中路由合同允许，模式错误才可投影目录已有且适用的 `runtime_unavailable`，否则仍按现有映射。禁止把未知码降成 request_invalid。实例错误继续用入参 code，原状态文件和持久状态保持。
- 验同一坏模式版本的诊断去重、健康版本撤销坏状态、三类失败互斥及旧粗剪正负用例。报告所列 31 个历史失败节点按证据逐个对照用例/原因/当前结果，缺少证据的节点单列未证，不把 31 当可消除数。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 模式和读盘错误 | 区分模式非法、实例错误、文件损坏，保留原记录。 | 模式异常后清空状态或返回空项目。 | 见上方验证命令 |
| TEST-04 故障夹具 | 分别注入三个根因及坏引用，覆盖同版本并发。 | 三分支复用同一个报错桩。 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：未引入第三方依赖。复用 jsonschema 和 RoughcutError；没有新增公开错误码，内部诊断与现有路由形状解耦。

## 固定规则

- 工作区主人是派你的会话 01a26a08-e51f-7941-a9e4-b53c2680df46，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
