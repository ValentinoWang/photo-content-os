# Acceptance Contract: 2026-12-31-Pho_R42-pair-guide

- Task ID: 2026-12-31-Pho_R42-pair-guide
- Contract version: 1
- Contract status: APPROVED
- Test baseline: PLANNED
- Acceptance owner: 制作台交付组
- Approval evidence: 按需求卡 2026-12-31-Pho_R42-pair-guide（提交 57ed68873837bef2f003e6d31f6c52ddde80b4a7）定稿，原话见需求卡 raw_request
- Request source: acceptance/requests/2026-W53/2026-12-31-Pho_R42-pair-guide/request.json
- SSOT node: none
- SSOT path: none
- Readiness mode: FORMAL
- Decision refs: none
- Assumption IDs: none
- Invalidation keys: photo.pair-guide
- AC budget: 4
- Baseline identity: 383c0d344443dd20ded8b08a7d1dc0c831071fa6
- Product Context refs: none
- Role Context refs: none
- Resolved Surface Contract refs: none
- Screen Contract ref: none
- Visual Contract refs: none
- UI Change declaration: none
- Human acceptance workspace: acceptance/human/2026-W53/2026-12-31-Pho_R42-pair-guide
## User and scenario

创作者首次连接策划台。

## Problem

旧提示指向已改名的入口。

## Expected outcome

照制作台设置里的提示到策划台操作，能找到每个按钮并生成配对码。

## Non-goals

配对接口和有效期沿用现有规则。

## Normal path

打开设置，按提示生成配对码。

## Exception paths

手机跳过选择连接方式。

## Invariants

页面和复制说明共用同一句话。

## Data impact

仅查看说明并生成配对码。

## Permissions

沿用设备连接权限。

## Performance and reliability

窄屏可读。

## Acceptance criteria

| ID | Class | Lane | Requirement | Verification layer | Mode | Blocking |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | behavior | machine/unit | 设置页和仓库安全测试通过 | 开发机界面测试 | Automatic | Yes |
| AC-02 | behavior | human | 照制作台设置里的提示到策划台操作，能找到每个按钮并生成配对码。 | 人工验收 | Human | No |

## Human acceptance

| ID | Summary | Checklist path | Required role | Blocking |
| --- | --- | --- | --- | --- |
| H-01 | 照制作台设置里的提示到策划台操作，能找到每个按钮并生成配对码。 | acceptance/human/2026-W53/2026-12-31-Pho_R42-pair-guide/checklist.md#h-01 | 产品负责人 | No |

## Protected acceptance tests

none

## Requirements-test traceability

| Requirement | Verification | Evidence target | Mode | Blocking |
| --- | --- | --- | --- | --- |
| AC-01 | 设置页和仓库安全测试 | agents-results/2026-12-31/2026-12-31-Pho_R42-pair-guide/acceptance/machine/unit | Automatic | Yes |
| AC-02 | 照制作台设置里的提示到策划台操作，能找到每个按钮并生成配对码。 | acceptance/human/2026-W53/2026-12-31-Pho_R42-pair-guide/checklist.md#h-01 | Human | No |
| H-01 | 照制作台设置里的提示到策划台操作，能找到每个按钮并生成配对码。 | acceptance/human/2026-W53/2026-12-31-Pho_R42-pair-guide/checklist.md#h-01 | 产品负责人 | No |

## Exploratory testing

对照电脑和手机上的取码说明。

## Production monitoring and rollback

按现有发布流程关注连接失败反馈。

## Risks and open decisions

策划台须为 1.5.0。
