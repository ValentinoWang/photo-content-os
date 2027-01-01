# Acceptance Contract: 2027-01-01-Pho_R46-visual-agent-borrowing

- Task ID: 2027-01-01-Pho_R46-visual-agent-borrowing
- Contract version: 1
- Contract status: APPROVED
- Test baseline: PLANNED
- Acceptance owner: 制作台交付组
- Approval evidence: 按需求卡 2027-01-01-Pho_R46-visual-agent-borrowing（提交 c86ed758d0d5594d404cb07c4f6db02380cf7efd）定稿，原话见需求卡 raw_request
- Request source: acceptance/requests/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/request.json
- SSOT node: none
- SSOT path: none
- Readiness mode: FORMAL
- Decision refs: none
- Assumption IDs: none
- Invalidation keys: photo.direct-pause-edit
- AC budget: 4
- Baseline identity: b45b1743c2a8c34d5956923f1f211a6aa6cf466d
- Product Context refs: none
- Role Context refs: none
- Resolved Surface Contract refs: none
- Screen Contract ref: none
- Visual Contract refs: none
- UI Change declaration: none
- Human acceptance workspace: acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing
## User and scenario

创作者看完脚本直出的成片，发现某一秒不对，想就地改。

## Problem

点一镜会跳回这一镜开头；第一次写镜头等得久。

## Expected outcome

暂停在哪一秒就从哪一秒改；第一次写镜头用低思考强度；讨论结论和三个来源都查得到。

## Non-goals

公共外壳、双柱组件、过程图和 Apellea 安装都不在本次范围。

## Normal path

暂停成片，点这一镜，写一句要怎么改，重写这一镜。

## Exception paths

镜头换了新版本时，原来的秒数作废，提示回到原样。

## Invariants

检查没过的重写和按意见重写，仍用默认思考强度。

## Data impact

计时记录多一项思考强度。

## Permissions

沿用制作台现有权限。

## Performance and reliability

七镜实测单镜写代码中位从 145.4 秒降到 61.7 秒，只有一份稿子、每档各跑一次。

## Acceptance criteria

| ID | Class | Lane | Requirement | Verification layer | Mode | Blocking |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | behavior | machine/unit | 直出页面、思考强度和仓库安全测试通过 | 开发机测试 | Automatic | Yes |
| AC-02 | behavior | human | 在开源与竞品库的手机页里搜得到 Apellea、VibeTrace、lucida，各写明能借什么。 | 人工验收 | Human | No |
| AC-03 | behavior | human | 综合稿里每条结论都有证据和理由，分歧单独列出。 | 人工验收 | Human | No |
| AC-04 | behavior | human | 成片暂停在某一镜中间再点这一镜，停在原来那一秒，输入框提示的秒数对得上。 | 人工验收 | Human | No |

## Human acceptance

| ID | Summary | Checklist path | Required role | Blocking |
| --- | --- | --- | --- | --- |
| H-01 | 在开源与竞品库的手机页里搜得到 Apellea、VibeTrace、lucida，各写明能借什么。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 综合稿里每条结论都有证据和理由，分歧单独列出。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-02 | 产品负责人 | No |
| H-03 | 成片暂停在某一镜中间再点这一镜，停在原来那一秒，输入框提示的秒数对得上。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-03 | 产品负责人 | No |

## Protected acceptance tests

none

## Requirements-test traceability

| Requirement | Verification | Evidence target | Mode | Blocking |
| --- | --- | --- | --- | --- |
| AC-01 | 直出页面、思考强度和仓库安全测试 | agents-results/2027-01-01/2027-01-01-Pho_R46-visual-agent-borrowing/acceptance/machine/unit | Automatic | Yes |
| AC-02 | 在开源与竞品库的手机页里搜得到 Apellea、VibeTrace、lucida，各写明能借什么。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-01 | Human | No |
| AC-03 | 综合稿里每条结论都有证据和理由，分歧单独列出。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-02 | Human | No |
| AC-04 | 成片暂停在某一镜中间再点这一镜，停在原来那一秒，输入框提示的秒数对得上。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-03 | Human | No |
| H-01 | 在开源与竞品库的手机页里搜得到 Apellea、VibeTrace、lucida，各写明能借什么。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 综合稿里每条结论都有证据和理由，分歧单独列出。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-02 | 产品负责人 | No |
| H-03 | 成片暂停在某一镜中间再点这一镜，停在原来那一秒，输入框提示的秒数对得上。 | acceptance/human/2026-W53/2027-01-01-Pho_R46-visual-agent-borrowing/checklist.md#h-03 | 产品负责人 | No |

## Exploratory testing

拿一份真实口播稿直出一次，留意低强度写的镜头有没有压字或空白。

## Production monitoring and rollback

看计时记录里低强度的重写率；比默认高，就把 FIRST_WRITE_EFFORT 改回 None。

## Risks and open decisions

低强度样本只有一份稿子，没有渲染成视频。
