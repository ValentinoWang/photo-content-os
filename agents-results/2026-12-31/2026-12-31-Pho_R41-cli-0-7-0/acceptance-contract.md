# Acceptance Contract: 2026-12-31-Pho_R41-cli-0-7-0
- Task ID: 2026-12-31-Pho_R41-cli-0-7-0
- Contract version: 1
- Contract status: APPROVED
- Test baseline: PLANNED
- Acceptance owner: 制作台交付组
- Approval evidence: 按需求卡 2026-12-31-Pho_R41-cli-0-7-0（提交 f77cd33fc7a6e6647dd3beb401de33c17963c7c2）定稿，原话见需求卡 raw_request
- Request source: acceptance/requests/2026-W53/2026-12-31-Pho_R41-cli-0-7-0/request.json
- SSOT node: none
- SSOT path: none
- Readiness mode: FORMAL
- Decision refs: none
- Assumption IDs: none
- Invalidation keys: photo.cli-070
- AC budget: 4
- Baseline identity: 9f9ab8abfe396820af8a65094f857df40f943e69
- Product Context refs: none
- Role Context refs: none
- Resolved Surface Contract refs: none
- Screen Contract ref: none
- Visual Contract refs: none
- UI Change declaration: none
- Human acceptance workspace: acceptance/human/2026-W53/2026-12-31-Pho_R41-cli-0-7-0
## User and scenario
创作者连接策划台。
## Problem
旧清单拒绝新版。
## Expected outcome
写着连上了，没有版本不支持的提示；策划台交来的稿子照常进制作台。
## Non-goals
保持页面原样。
## Normal path
把电脑上的 mediapilot 升到 0.7.0。打开制作台，看右上角和策划台的连接。
## Exception paths
未列版本仍拒绝。
## Invariants
旧版继续可用。
## Data impact
沿用稿件格式。
## Permissions
沿用连接权限。
## Performance and reliability
保留原有连接超时。
## Acceptance criteria
| ID | Class | Lane | Requirement | Verification layer | Mode | Blocking |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | behavior | machine/unit | 真包五文件全部通过，0.7.0 参数化用例无跳过 | 开发机真包测试 | Automatic | Yes |
| AC-02 | behavior | human | 把电脑上的 mediapilot 升到 0.7.0。打开制作台，看右上角和策划台的连接。写着连上了，没有版本不支持的提示；策划台交来的稿子照常进制作台。 | 人工验收 | Human | No |
## Human acceptance
| ID | Summary | Checklist path | Required role | Blocking |
| --- | --- | --- | --- | --- |
| H-01 | 写着连上了，没有版本不支持的提示；策划台交来的稿子照常进制作台。 | acceptance/human/2026-W53/2026-12-31-Pho_R41-cli-0-7-0/checklist.md#h-01 | 产品负责人 | No |
## Protected acceptance tests
none
## Requirements-test traceability
| Requirement | Verification | Evidence target | Mode | Blocking |
| --- | --- | --- | --- | --- |
| AC-01 | 真包测试 | agents-results/2026-12-31/2026-12-31-Pho_R41-cli-0-7-0/acceptance/machine/unit | Automatic | Yes |
| AC-02 | 写着连上了，没有版本不支持的提示；策划台交来的稿子照常进制作台。 | acceptance/human/2026-W53/2026-12-31-Pho_R41-cli-0-7-0/checklist.md#h-01 | Human | No |
| H-01 | 写着连上了，没有版本不支持的提示；策划台交来的稿子照常进制作台。 | acceptance/human/2026-W53/2026-12-31-Pho_R41-cli-0-7-0/checklist.md#h-01 | 产品负责人 | No |
## Exploratory testing
检查未列版本。
## Production monitoring and rollback
按现有发布流程关注连接失败反馈。
## Risks and open decisions
本人电脑验证真实连接。
