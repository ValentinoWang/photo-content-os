<!-- drive-task-kind: unit -->

## 背景

仅离线代码与替身，不真跑、不调付费接口。

P1 直出单镜边界和安全复用。执行边界以 `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md`、`~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md` 为准。证据和反例口径见 `~/Desktop/创业项目/内容创作/production-desk/agents-results/2026-12-12/backend-hotspots/report.md` 第三、四节。

## 单元

| 单元 | 文件（写集白名单） | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| F P1 直出单镜边界和安全复用 | `~/Desktop/创业项目/内容创作/production-desk/scripts/direct_video/media.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/tests/test_backend_hotspots_direct_render.py` | `media.py` 53–117、127–195，参考 `video_black_frames.py` 12–45 及既有 `concat_schedule` | 依赖 E 的最终时钟对照。按现有阈值提前拦截空帧，只复用可证明等价的缓存产物。 | `'~/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox' run "$PWD" -- /bin/bash -c 'exec "$PWD/.venv/bin/python" -m pytest -q "$PWD/tests/test_backend_hotspots_direct_render.py" "$PWD/tests/test_r276_direct_media.py" "$PWD/tests/test_r276_direct_d.py" "$PWD/tests/test_r277_revisions.py" "$PWD/tests/test_r278_style_base.py" "$PWD/tests/test_video_black_frames.py"'` | 错误定位到镜号和局部帧，三类素材全量/增量对拍一致，缓存坏走重建，终检按旧合同运行。 |

- 目标层：medium
- 基准 `~/Desktop/创业项目/内容创作/production-desk`。白名单映射到授权 worktree。总控从含上游补丁的验证 worktree 根执行，`$PWD` 为绝对路径。执行方交独立补丁和轻量语法检查；总控在开发机跑 pytest。旧断言和保护绑定冻结。
- 既有文件在白名单内时也只有本卡列出的实现/夹具改动；旧断言及覆盖条件冻结。白名单外共享文件、生产数据、真实素材和既有安装环境均无授权写入。使用临时素材、故障注入和替身服务，禁止真实付费调用、提交、推送、部署。

## 依赖与回执

- E → F 等待 初写、改稿、配音重定时进入 LocalMedia.render 的最终帧时钟约定与分阶段同输入基线回执。

## 验收标准

- 单镜使用已渲染首末帧和既有内容判定，匹配最终判定的采样口径与阈值，合成前报告镜号与局部帧；暗场含字幕等合法视觉内容保持可用。缓存命中仍需验证边界和完整性。保留中间帧由最终全帧扫描拦截、发布前完整复验，以及版本快照行为。
- 产物键只接受 HTML 与依赖内容摘要、实际帧数、画幅、帧率、渲染版本和配音时钟一致；同时校验成本所需的 mtime_ns、size 和内容摘要。采用现有安全缓存路径及原子落盘，版本变动或损坏重建，证据不足时重算，成片需要全部重排时做全量重排。既有渲染与编码规格维持。
- 用 10 镜、7 镜、单镜样稿同输入全量/增量对拍，核对 1855/4284 帧的序列、字幕、音轨、帧边界、未改镜摘要与成功时间。测试局部 0 帧空白、最后一帧空白、合法暗场、中途空帧和缓存损坏，记录重建、渲染与合成的计数差异。B06 concat_schedule 与 B10 成功时间只回归。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 缓存损坏 | 同最终时钟验依赖、文件摘要与状态，损坏重建。 | 缓存短缺时直接当成功。 | 见上方验证命令 |
| TEST-04 视频夹具 | 覆盖暗场、局部和中途空帧、合成前后完整计数。 | 只比较退出码或海报。 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：未引入第三方依赖。复用 frame_content、既有视频派生物和最终检查；保留 LocalMedia.render 的返回形状。

## 固定规则

- 工作区主人是派你的会话 01a26a08-e51f-7941-a9e4-b53c2680df46，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
