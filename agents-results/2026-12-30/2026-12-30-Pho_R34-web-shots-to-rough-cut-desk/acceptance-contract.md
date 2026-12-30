# Acceptance Contract: 2026-12-30-Pho_R34-web-shots-to-rough-cut-desk

- Task ID: 2026-12-30-Pho_R34-web-shots-to-rough-cut-desk
- Contract version: 1
- Contract status: APPROVED
- Test baseline: PLANNED
- Acceptance owner: 总控 Claude
- Approval evidence: 按需求卡 2026-12-30-Pho_R34-web-shots-to-rough-cut-desk（提交 6d9cabc6556c1e7175b1aa51532d5198a255be05）定稿，原话见需求卡 raw_request
- Request source: acceptance/requests/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/request.json
- SSOT node: none
- SSOT path: none
- Readiness mode: FORMAL
- Decision refs: none
- Assumption IDs: none
- Invalidation keys: photo.web-shots-to-rough-cut-desk
- AC budget: 5
- Baseline identity: 2c5c909288128f5586762bfdcedaebd655f4ccb5
- Product Context refs: none
- Role Context refs: none
- Resolved Surface Contract refs: none
- Screen Contract ref: none
- Visual Contract refs: none
- UI Change declaration: none
- Human acceptance workspace: acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk

## User and scenario

在策划台选好分镜素材并交给电脑后，使用制作台打开这篇作品、查看分镜与粗剪、换段落或改起止并处理冲突与缺片的创作者。

## Problem

此前策划台选好的分镜素材和起止无法直接带入制作台粗剪页；电脑端改完选段也不能写回策划台，两边同时改动容易互相覆盖，原片缺失、超片长或素材撤回也缺少逐镜说明。

## Expected outcome

1. 在制作台打开这篇作品，分镜页和粗剪页直接使用网页选好的素材和起止，按分镜顺序摆好，预览可播放。
2. 电脑上换段落或改起止会写回策划台，写回后重新打开或重排仍保持为 `synced`；没改的镜头不变。
3. 网页和电脑同时改同一镜时列出两边各自的选法，由人选择后才继续，不自动覆盖对方。
4. 原片不在这台电脑、段落超出片长、素材已撤回等缺片情况逐镜写明原因和怎么办，其余镜头照常摆好。
5. 默认启动电脑端监控自动探测 ffmpeg/ffprobe 并上报 `video_tools`（launchd 最小 PATH 下也补齐 Homebrew 目录），不把在线设备误判为离线。

## Non-goals

- 网页上改起止的新样子归策划台
- 不真调按量收费的接口

## Normal path

1. 在策划台给三个镜头各选一条素材，交给电脑 → 在制作台打开这篇作品，进粗剪页点预览，三段按分镜顺序摆好，起止和网页上选的一样，预览能放。
2. 在制作台把第二镜换成另一段，再改第三镜的起止 → 回策划台看这篇作品的分镜，第二、三镜显示电脑上最后用的那一段和起止，第一镜没变。
3. 网页和电脑都改同一镜 → 在制作台打开分镜页，这一镜列出两边各自的选法，选一个以后才继续，没有自动盖掉谁。
4. 把一镜的原片移走，另一镜的素材在网页上撤回 → 打开粗剪页，这两镜各写明原因和怎么办，其余镜头照常摆好。

## Exception paths

- 原片移走、外接盘离线、版本已删除、选段超出片长、素材已撤回或数据不可读时，各自保留真实原因码与提示文案，不被分镜备注或「还没对上」覆盖，其余正常镜头继续排片。
- 写回后重开分镜页或重排粗剪时，已确认选段继续按本机素材核验并保持 `synced`；旧快照迟到不覆盖已写回状态。
- 自动配对（`source="auto"`）不覆盖人工已锁定的选段（返回 `person_locked` / `manual_source_required`）。
- 重复领单与重复写回保持幂等，不产生第二份项目、运行记录或绑定。
- 缺少或损坏的 ffmpeg/ffprobe 在心跳中按真实状态上报，不抛出异常打断监控。

## Invariants

- 未被改动的镜头、原片和本机素材索引不被修改。
- 双边冲突未经人选定不自动覆写任何一侧。
- 重复领单和重复写回不产生重复项目或重复绑定。
- 缺片原因码不被泛化备注覆盖。

## Data impact

本机作品分镜表在写回确认后落盘 `confirmedAsset`（并统一清理旧 `confirmed*` 字段，删除 `confirmedSpan` 与 `stale_handoff`）；无数据库迁移变更。

## Permissions

沿用现有策划台设备配对与交接鉴权校验；`source="auto"` 无法覆盖人工选段。

## Performance and reliability

默认心跳探测 ffmpeg/ffprobe 使用既有指纹缓存（失败不缓存、可重试恢复）；单进程跑 32 份相关测试及真实 0.6.0 安装包测试通过。

## Acceptance criteria

| ID | Class | Lane | Requirement | Verification layer | Mode | Blocking |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | behavior | machine/unit | 当前源码（提交 `9c753887f556df407f584dab29b8de569ef4cafc`，Git tree `b9f7b47409aa66046bce2eb04a00be71c47ef332`，在 `6d9cabc6556c1e7175b1aa51532d5198a255be05` 之上仅往 `scripts/repository-safety-media-allowlist.json` 新增 4 张验收卡参考图条目，无业务代码、接口或测试差异）满足：1）开发机单进程跑 32 份相关测试全过（含 `board_arrange` 23、`storyboard_table` 43、`cut_plan_api` 17、`cut_page_ui` 4、`board_page_ui` 7、`refine_session` 32、`r226_api` 31、`r226_drafts` 20、`r226_jobs` 57、`planning_desk_port` 88、`trip_text_jobs` 22 等）；2）装真 0.6.0 包跑 `p1a_studio_project_pick` 18、`p1a_installed_watch` 78、`first_cut_gate` 12 全过；3）12-30 用示例素材对预发布站真机走过：网页选 3 镜、交给电脑、领单、按分镜摆好、渲染预览 19.5 秒和切点吻合；电脑改第 2、3 镜写回，网页显示新的，第 1 镜没动；两边都改时列出两种选法；三种缺片各写各的原因；重复领单和重复写回不出第二份；4）`check_repository_safety.py --base origin/dev` 通过。 | 单元、集成、真包测试、预发布实跑与安全检查 | Automatic | Yes |
| AC-02 | behavior | human | 在策划台给三个镜头各选一条素材，交给电脑；在制作台打开这篇作品，进粗剪页点预览，三段按分镜顺序摆好，起止和网页上选的一样，预览能放。 | 人工验收 | Human | No |
| AC-03 | behavior | human | 在制作台把第二镜换成另一段，再改第三镜的起止；回策划台看这篇作品的分镜，第二、三镜显示电脑上最后用的那一段和起止，第一镜没变。 | 人工验收 | Human | No |
| AC-04 | behavior | human | 网页和电脑都改同一镜，再在制作台打开分镜页，这一镜列出两边各自的选法，选一个以后才继续，没有自动盖掉谁。 | 人工验收 | Human | No |
| AC-05 | behavior | human | 把一镜的原片移走，另一镜的素材在网页上撤回，再打开粗剪页，这两镜各写明原因和怎么办，其余镜头照常摆好。 | 人工验收 | Human | No |

## Human acceptance

| ID | Summary | Checklist path | Required role | Blocking |
| --- | --- | --- | --- | --- |
| H-01 | 三段按分镜顺序摆好，起止和网页上选的一样，预览能放。 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 第二、三镜显示电脑上最后用的那一段和起止，第一镜没变。 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-02 | 产品负责人 | No |
| H-03 | 冲突镜头列出两边各自的选法，选一个以后才继续，没有自动盖掉谁。 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-03 | 产品负责人 | No |
| H-04 | 缺失和撤回两镜各写明原因和怎么办，其余镜头照常摆好。 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-04 | 产品负责人 | No |

## Protected acceptance tests

none

## Requirements-test traceability

| Requirement | Verification | Evidence target | Mode | Blocking |
| --- | --- | --- | --- | --- |
| AC-01 | 开发机 32 份测试、真 0.6.0 包 3 份测试、12-30 预发布站示例素材实跑与仓库安全检查（`9c753887` 仅登记 4 张参考图） | agents-results/2026-12-30/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/acceptance/machine/unit | Automatic | Yes |
| AC-02 | 人工验收按分镜顺序摆好与预览播放 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-01 | Human | No |
| AC-03 | 人工验收电脑修改写回策划台与未改镜头保持不变 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-02 | Human | No |
| AC-04 | 人工验收双边冲突并列展示与人选收敛 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-03 | Human | No |
| AC-05 | 人工验收缺片与撤回逐镜说明且其余镜头照常摆好 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-04 | Human | No |
| H-01 | 三段按分镜顺序摆好，起止和网页上选的一样，预览能放。 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 第二、三镜显示电脑上最后用的那一段和起止，第一镜没变。 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-02 | 产品负责人 | No |
| H-03 | 冲突镜头列出两边各自的选法，选一个以后才继续，没有自动盖掉谁。 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-03 | 产品负责人 | No |
| H-04 | 缺失和撤回两镜各写明原因和怎么办，其余镜头照常摆好。 | acceptance/human/2026-W53/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/checklist.md#h-04 | 产品负责人 | No |

## Exploratory testing

由产品负责人在制作台「项目」里打开作品，完成按分镜预览、改镜写回、双边冲突选择及缺片/撤回查看的真实操作核对。

## Production monitoring and rollback

沿用项目发布和回退流程；若发现写回或心跳异常可回退本批提交并继续保留原有交接流程。

## Risks and open decisions

H-01～H-04 已附合成示例画面参考图，待产品负责人在真实环境完成操作确认。已有卡重叠说明：
- `2026-12-28-Pho_R37-accept-desktop-041`（已通过）：声明 `unaffected`；未改 0.4.1 版本白名单或配对接收，真 0.6.0 包 `p1a_installed_watch`（78）、`p1a_studio_project_pick`（18）、`first_cut_gate`（12）全过。
- `2026-12-26-Pho_R35-footage-text-to-planning`（待验收，未通过，按门禁规则声明 `independent` 而非 `unaffected`）：R35 管新视频自动传文字和小图、补传与撤回，R34 管分镜选镜进粗剪与写回；`trip_text_jobs` 22 通过。
- `2026-12-29-Pho_R38-accept-desktop-050`、`2026-12-29-Pho_R39-phone-photos`：目前尚无已递交验收卡（仅需求卡），因此不写入 `handoff.json` 关系字段；范围均未受影响（R38 管 0.5.0 版本识别，R39 管手机照片整理与相册）。
