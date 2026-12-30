# Acceptance Contract: 2026-12-31-Pho_R40-compare-fixes

- Task ID: 2026-12-31-Pho_R40-compare-fixes
- Contract version: 1
- Contract status: APPROVED
- Test baseline: PLANNED
- Acceptance owner: 制作台交付组
- Approval evidence: 按需求卡 2026-12-31-Pho_R40-compare-fixes（提交 485840cddf5318b7f12923d189c5a9de7bc5b151）定稿，原话见需求卡 raw_request
- Request source: acceptance/requests/2026-W53/2026-12-31-Pho_R40-compare-fixes/request.json
- SSOT node: none
- SSOT path: none
- Readiness mode: FORMAL
- Decision refs: none
- Assumption IDs: none
- Invalidation keys: photo.compare-fixes
- AC budget: 4
- Baseline identity: c22b9d9cb773fa47006ca92cd935186c89ea372d
- Product Context refs: none
- Role Context refs: none
- Resolved Surface Contract refs: none
- Screen Contract ref: none
- Visual Contract refs: none
- UI Change declaration: none
- Human acceptance workspace: acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes
## User and scenario

创作者在电脑上挑选分镜、连接策划台。

## Problem

空栏挤窄候选，连接失败时提示不清。

## Expected outcome

分镜表电脑版右边一整栏是空的，把表格挤窄了，默认收起，要用再打开。
连上策划台的弹窗补了稿子：六格数字一直在，正在取、核对、过期、连不上四步大小不变。
出错的话说人话，不写「稍后再跑」。

## Non-goals

连接的接口、六位数字的有效期和核对方式不动
口播稿和剪辑方案两页的右边栏不动

## Normal path

打开同步作品查看分镜，再到素材库连接策划台。

## Exception paths

数字过期可换一组，断网时显示重试入口。

## Invariants

连接有效期和核对方式沿用原规则。

## Data impact

仅查看测试作品和连接状态。

## Permissions

沿用设备连接权限。

## Performance and reliability

取码、等待、过期和失败时保持弹窗大小一致。

## Acceptance criteria

| ID | Class | Lane | Requirement | Verification layer | Mode | Blocking |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | behavior | machine/unit | 连接、传送、分镜、剪本框、脚本和方案六份测试通过 | 开发机界面测试 | Automatic | Yes |
| AC-02 | behavior | human | 等连上策划台，用电脑打开一篇已同步、有两段候选的作品，点「分镜」。点击右上角的「打开辅助栏」。表格占满整个宽度，两段候选能并排看；右上角点「打开辅助栏」能打开右边栏。 | 人工验收 | Human | No |
| AC-03 | behavior | human | 断开策划台，到素材库的「传到策划台」点「连上策划台」。等数字过期，点「换一组」。看到六格数字和一句怎么做，按钮是「打开网页」；放到过期后数字变淡，能「换一组」。换好后显示新的六格数字。 | 人工验收 | Human | No |
| AC-04 | behavior | human | 在素材库打开「传到策划台」，断网后点「连上策划台」。写「暂时连不上策划台，等一会儿再试。」，有「再试一次」。 | 人工验收 | Human | No |

## Human acceptance

| ID | Summary | Checklist path | Required role | Blocking |
| --- | --- | --- | --- | --- |
| H-01 | 表格占满整个宽度，两段候选能并排看；右上角点「打开辅助栏」能打开右边栏。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 看到六格数字和一句怎么做，按钮是「打开网页」；放到过期后数字变淡，能「换一组」。换好后显示新的六格数字。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-02 | 产品负责人 | No |
| H-03 | 写「暂时连不上策划台，等一会儿再试。」，有「再试一次」。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-03 | 产品负责人 | No |

## Protected acceptance tests

none

## Requirements-test traceability

| Requirement | Verification | Evidence target | Mode | Blocking |
| --- | --- | --- | --- | --- |
| AC-01 | 六份界面测试 | agents-results/2026-12-31/2026-12-31-Pho_R40-compare-fixes/acceptance/machine/unit | Automatic | Yes |
| AC-02 | 表格占满整个宽度，两段候选能并排看；右上角点「打开辅助栏」能打开右边栏。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-01 | Human | No |
| H-01 | 表格占满整个宽度，两段候选能并排看；右上角点「打开辅助栏」能打开右边栏。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-01 | 产品负责人 | No |
| AC-03 | 看到六格数字和一句怎么做，按钮是「打开网页」；放到过期后数字变淡，能「换一组」。换好后显示新的六格数字。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-02 | Human | No |
| H-02 | 看到六格数字和一句怎么做，按钮是「打开网页」；放到过期后数字变淡，能「换一组」。换好后显示新的六格数字。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-02 | 产品负责人 | No |
| AC-04 | 写「暂时连不上策划台，等一会儿再试。」，有「再试一次」。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-03 | Human | No |
| H-03 | 写「暂时连不上策划台，等一会儿再试。」，有「再试一次」。 | acceptance/human/2026-W53/2026-12-31-Pho_R40-compare-fixes/checklist.md#h-03 | 产品负责人 | No |

## Exploratory testing

切换电脑和手机宽度检查弹窗。

## Production monitoring and rollback

按现有发布流程关注连接失败反馈。

## Risks and open decisions

测试使用色块素材与示例数字，真实设备由产品负责人验收。
