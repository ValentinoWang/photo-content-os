# Acceptance Contract: 2026-12-26-Pho_R35-footage-text-to-planning

- Task ID: 2026-12-26-Pho_R35-footage-text-to-planning
- Contract version: 1
- Contract status: APPROVED
- Test baseline: PLANNED
- Acceptance owner: 总控 Claude
- Approval evidence: 按需求卡 2026-12-26-Pho_R35-footage-text-to-planning（提交 1c9cb0bdb51d05886a06d0e0d8a6a549d9ad3bd8）定稿，原话见需求卡 raw_request
- Request source: acceptance/requests/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/request.json
- SSOT node: none
- SSOT path: none
- Readiness mode: FORMAL
- Decision refs: none
- Assumption IDs: none
- Invalidation keys: photo.footage-text-to-planning
- AC budget: 5
- Baseline identity: 958486f2164e8b0dc0438770a7ad330fa84b9b04
- Product Context refs: none
- Role Context refs: none
- Resolved Surface Contract refs: none
- Screen Contract ref: none
- Visual Contract refs: none
- UI Change declaration: none
- Human acceptance workspace: acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning

## User and scenario

在开启自动传送和小图的账号里，使用制作台导入、处理视频，并在策划台查看和使用素材文字及画面小图的创作者。

## Problem

此前素材文字传到策划台需要手动逐行勾选，新导入的一趟不会自动上传，也不能方便地补传旧素材、核对策划台实际收到的内容或整趟撤回。

## Expected outcome

1. 管理员统一设置要传哪些内容，默认开启自动传送和小图，创作者无需逐行勾选。
2. 新导入的一趟视频处理完后，制作台自动把画面描述和说话内容传到策划台，每段画面尽量配一张清楚的小图，说话内容不单独配图。
3. 原片和录音留在电脑里；标了「先别公开」的视频和管理员设为跳过的内容不传。
4. 开启自动传送前已有的素材，点「一起传上去」才传；以前手动勾过的素材保留原来的选择。
5. 能查看策划台实际收到的内容；给自动传过的一趟补进新视频处理完会自动更新；撤回后策划台不再显示这一趟的文字和小图。

## Non-goals

- 照片另走图文流程
- 识别风声和音乐
- 写稿时怎样引用素材另行验收

## Normal path

1. 在开启自动传送和小图的账号里留一趟旧素材，导入一趟新视频并等画面和说话内容处理完 → 策划台自动出现新的一趟，旧的一趟仍未传送。
2. 在策划台查看新传的一趟并对照制作台里显示的已传内容，再往这一趟加一条视频并等处理完 → 两边文字和画面小图一致，新增片段可见，旧片段无重复，不含原片、录音、文件名或标了「先别公开」的视频。
3. 在制作台撤回新传的一趟，刷新策划台，再点「一起传上去」 → 旧素材出现在策划台，已撤回的那趟没有重新出现且文字和小图均不可见，电脑上的原片仍在。

## Exception paths

- 读不到管理员默认设置且无本账号有效缓存时，暂不自动传，不猜测默认值。
- 新旧边界文件丢失或损坏时立即暂停自动传，避免把旧素材全部传上去。
- 发送超时或结果不明时先对账，不盲目重发。
- 小图截取失败、源片缺失或读盘出错时只省图不截字，文字照常传送。
- 撤回后不会在重启、自动传或补传时被重新发回策划台。

## Invariants

- 原片、声音和本地文件名不离开电脑。
- 标了「先别公开」的视频及命中跳过词的内容不传送。
- 以前手动勾选过的素材保持原有选择，后台不擅自扩大范围。
- 撤回只撤策划台文字和小图，不动电脑上的原片。

## Data impact

本机状态目录下新增/维护按趟状态、按服务和账号隔离的默认设置缓存、新旧边界和后台任务进度；无数据库迁移变更。

## Permissions

沿用现有策划台账号登录与管理员默认设置权限校验；创作者无法覆盖管理员跳过规则。

## Performance and reliability

后台每 60 秒检查一次素材索引变化，每 10 分钟重读一次管理员开关；一次只传一趟，断网或限流按退避重试；单趟小图不超过 100 张或整趟 8 MiB。

## Acceptance criteria

| ID | Class | Lane | Requirement | Verification layer | Mode | Blocking |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | behavior | machine/unit | 当前源码（提交 `22841c93aab3614c4535d6363ce977b836c88e16`，Git tree `abe53367bb9a4b51841ff09b5ee998bcbc7c9cc9`，在 `edae830be70273f7f29adfe679566cd98359980e` 之上仅往 `scripts/repository-safety-media-allowlist.json` 登记 3 张参考图，无业务代码或测试改动）完成：1）真实电脑端 0.6.0 对预发布站实跑一遍（示例素材，`1c9cb0bd`）：配对、点允许、自动传一趟 2.5 秒（2 条视频 4 行字 3 张小图，提到孩子的那一行没传，以前的那趟没动），补传以前的那趟成功，撤回后策划台列表显示已撤回且后台再跑一轮未重传，手动再传成功且次数变为第 2 版；2）`edae830b` 修复 `trip_text_jobs.jobs_status` 静默吞错（改为具体异常、记日志不含路径与账号、设 `autoSendSource=unreadable` 且不再回退 `boundary.lastAutoSend`）后在开发机重跑 4 份相关测试全过：`trip_text_jobs` 22、`trip_text_history` 5、`trip_text_defaults` 22、`library_text_page_ui` 5；其余引录 `1c9cb0bd` 全过结果：`desk_connect` 3、`planning_desk_port` 82、`trip_text_send` 8、`trip_text_delivery` 17、`trip_text` 6、`import_direction` 3、`desktop_openapi_route_sync` 4，装上真的 0.6.0 包跑 `p1a_installed_watch` 77、`p1a_studio_project_pick` 18；3）`extreme_harness.py check-diff` findings=0、`check_repository_safety.py --base origin/dev` 通过。 | 单元、集成、预发布实跑与安全检查 | Automatic | Yes |
| AC-02 | behavior | human | 在开启自动传送和小图的账号里留一趟以前没传过的素材，导入一趟新视频并等画面和说话内容处理完再打开策划台，新的一趟自动出现且无需逐行勾选，以前的那趟仍未传送。 | 人工验收 | Human | No |
| AC-03 | behavior | human | 在策划台打开新传的一趟并对照制作台里显示的已传内容，再往这一趟加一条视频等处理完再查看，两边的文字和画面小图一致，能看到新增片段，旧片段没有重复，没有原片、录音、文件名或标了「先别公开」的视频。 | 人工验收 | Human | No |
| AC-04 | behavior | human | 在制作台撤回刚才新传的一趟并刷新策划台，再点「一起传上去」等传完再查看两趟素材，以前没传的那趟出现在策划台，已撤回的那趟没有重新出现且文字和小图都看不到，电脑上的原片仍在。 | 人工验收 | Human | No |

## Human acceptance

| ID | Summary | Checklist path | Required role | Blocking |
| --- | --- | --- | --- | --- |
| H-01 | 导入新视频后策划台自动出现，无需逐行勾选；旧素材仍未传送。 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 制作台与策划台已传文字和小图一致，补进新视频后自动更新且无重复，不含原片、录音、文件名或私密视频。 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-02 | 产品负责人 | No |
| H-03 | 撤回后策划台不再显示文字和小图，补传旧素材时已撤回的一趟不重现，本机原片仍在。 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-03 | 产品负责人 | No |

## Protected acceptance tests

none

## Requirements-test traceability

| Requirement | Verification | Evidence target | Mode | Blocking |
| --- | --- | --- | --- | --- |
| AC-01 | 预发布站 0.6.0 实跑、开发机 4 份重跑测试及 9 份引录测试、`extreme-ratchet` 与仓库安全检查（`22841c93` 仅登记 3 张参考图） | agents-results/2026-12-30/2026-12-26-Pho_R35-footage-text-to-planning/acceptance/machine/unit | Automatic | Yes |
| AC-02 | 人工验收新视频自动传送与新旧边界 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-01 | Human | No |
| AC-03 | 人工验收已传内容一致、补片更新与隐私过滤 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-02 | Human | No |
| AC-04 | 人工验收撤回、补传旧素材与原片保留 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-03 | Human | No |
| H-01 | 导入新视频后策划台自动出现，无需逐行勾选；旧素材仍未传送。 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 制作台与策划台已传文字和小图一致，补进新视频后自动更新且无重复，不含原片、录音、文件名或私密视频。 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-02 | 产品负责人 | No |
| H-03 | 撤回后策划台不再显示文字和小图，补传旧素材时已撤回的一趟不重现，本机原片仍在。 | acceptance/human/2026-W52/2026-12-26-Pho_R35-footage-text-to-planning/checklist.md#h-03 | 产品负责人 | No |

## Exploratory testing

由产品负责人在制作台和策划台上完成导入新视频、补进一条视频、撤回和补传旧素材的真实操作核对。

## Production monitoring and rollback

沿用项目发布和回退流程；若发现异常可关闭管理员 `autoSend` 默认开关或撤回已传趟次。

## Risks and open decisions

H-01、H-02、H-03 已附示例素材拍摄的真实界面参考图，待产品负责人在真实环境完成操作确认；`22841c93aab3614c4535d6363ce977b836c88e16` 仅往媒体放行名单登记 3 张参考图，修复提交 `edae830be70273f7f29adfe679566cd98359980e` 已重跑 4 份相关测试并过 `extreme-ratchet`，其余预发布站实跑与 9 份测试引录自 `1c9cb0bdb51d05886a06d0e0d8a6a549d9ad3bd8`。
