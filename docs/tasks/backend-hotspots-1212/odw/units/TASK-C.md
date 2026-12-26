<!-- drive-task-kind: unit -->

## 背景

仅离线代码与替身，不真跑、不调付费接口。

P1 Studio 预览索引与清单汇总。执行边界以 `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md`、`~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md` 为准。证据和反例口径见 `~/Desktop/创业项目/内容创作/production-desk/agents-results/2026-12-12/backend-hotspots/report.md` 第三、四节。

## 单元

| 单元 | 文件（写集白名单） | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| C P1 Studio 预览索引与清单汇总 | `~/Desktop/创业项目/内容创作/production-desk/studio/media_review.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/tests/test_backend_hotspots_media_review.py` | `media_review.py` 75–95、127–140、`evidence_document`、`shots`、`piece`、`media` | 依赖 B 的进程内清单读取约定。统一同一版本的索引、可读性和汇总出口，读取时再核验。 | `'~/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox' run "$PWD" -- /bin/bash -c 'exec "$PWD/.venv/bin/python" -m pytest -q "$PWD/tests/test_backend_hotspots_media_review.py" "$PWD/tests/test_studio_review.py" "$PWD/tests/test_plan_inbox_batches.py" "$PWD/tests/test_r226_api.py"'` | 缺件不发坏链接，换版与补件可立即观察，原帧编号和响应形状不变，访问成本有对照。 |

- 目标层：medium
- 基准 `~/Desktop/创业项目/内容创作/production-desk`。白名单映射到授权 worktree。总控从含上游补丁的验证 worktree 根执行，`$PWD` 为绝对路径。执行方交独立补丁和轻量语法检查；总控在开发机跑 pytest。旧断言和保护绑定冻结。
- 既有文件在白名单内时也只有本卡列出的实现/夹具改动；旧断言及覆盖条件冻结。白名单外共享文件、生产数据、真实素材和既有安装环境均无授权写入。使用临时素材、故障注入和替身服务，禁止真实付费调用、提交、推送、部署。

## 依赖与回执

- B → C 等待 可调用的 studio.inbox_manifest.read_inbox_manifest 与缺失、损坏、读取失败分类及原始字节摘要对照回执。

## 验收标准

- 复用 B 交付的读取结果，在一次处理内算计数与 capture times，区分缺失和坏清单。基于 shots.json 的证据版本派生 (kind, identifier) 索引，共用于列表、封面、帧和视频读取。按原帧槽编号生成 URL，已知坏地址从已有 `frames` 过滤，视频缺预览时使用已有的 `preview: null` 表示。保留镜头、决定、排序和确认摘要；不借机改公开字段。任何需扩展公开状态的情况交总控。
- 索引携带项目与证据版本，包含可见派生物状态的失效条件。只缓存已证明可用的计算；无法证明外部生成/删除可失效时，用受限实时核验保鲜。读取时继续检查授权、根目录及每级软链，补件立即可见，禁止回退到原始媒体或掩盖目录/磁盘读取错误。
- 固定 0、2 帧存在且 1 缺失的合成用例，另造无视频预览、有效、全缺、坏清单、软链越界、无权和并发换版。重复访问比较同版本解析、遍历、stat/open、读取字节、锁等待与 P95；固定当前页放大无关项目 10 倍，保留成功主体、公开错误与帧编号。记录跨目录依赖无环证据。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 清单/证据不可读 | 将缺件同损坏或越界区分，读取时仍校验。 | 坏清单返回空成功。 | 见上方验证命令 |
| TEST-04 成本对照 | 覆盖缺中间帧、换版与无效软链，固定真实形态和规模。 | 只测一个正常项目。 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：未引入第三方依赖。使用 B 的事实读取与现有 safe_file；保持 media_counts 和既有路由接口。

## 固定规则

- 工作区主人是派你的会话 01a26a08-e51f-7941-a9e4-b53c2680df46，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
