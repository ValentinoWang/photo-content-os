# Acceptance Contract: 2026-12-28-Pho_R37-accept-desktop-041

- Task ID: 2026-12-28-Pho_R37-accept-desktop-041
- Contract version: 1
- Contract status: APPROVED
- Test baseline: PLANNED
- Acceptance owner: 总控 Claude
- Approval evidence: 总控会话 b54a8573 按需求卡 2026-12-28-Pho_R37-accept-desktop-041 定稿，原话见需求卡 raw_request
- Request source: acceptance/requests/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/request.json
- SSOT node: none
- SSOT path: none
- Readiness mode: FORMAL
- Decision refs: none
- Assumption IDs: none
- Invalidation keys: photo.bridge.desktop-version
- AC budget: 4
- Baseline identity: 578307fd39c157c0b3ebd209db454a194f739b63
- Product Context refs: none
- Role Context refs: none
- Resolved Surface Contract refs: none
- Screen Contract ref: none
- Visual Contract refs: none
- UI Change declaration: none
- Human acceptance workspace: acceptance/human/2026-W53/2026-12-28-Pho_R37-accept-desktop-041

## User and scenario

在装了最新电脑端 0.4.1 的电脑上使用制作台与策划台配对、交接视频的创作者。

## Problem

现在对外只发电脑端 0.4.1，制作台却只认 0.3.0 和 0.4.0，新装的人配对和视频交接会被拒。

## Expected outcome

把 0.4.1 加进制作台认得的版本，装了 0.4.1 的电脑能正常配对和接收视频；不认识的版本照旧拒绝。

## Non-goals

不改电脑端；不放宽成任意版本都认。

## Normal path

1. 在装了电脑端 0.4.1 的电脑上打开制作台，连接策划台 → 能连上，不提示版本不支持。
2. 在策划台把一件视频交给制作台，并在制作台打开这件视频 → 制作台收到这件视频，能接着做。

## Exception paths

遇到不在支持清单里的电脑端版本时，制作台照旧拒绝连接，不放宽成任意版本都认。

## Invariants

原有的 0.3.0 和 0.4.0 兼容行为保持不变；不认识的版本照旧拒绝。

## Data impact

无数据结构或迁移变更。

## Permissions

沿用现有配对与交接权限校验。

## Performance and reliability

只增加一个已核对过入口参数与能力清单的电脑端版本，不改变其余运行路径。

## Acceptance criteria

| ID | Class | Lane | Requirement | Verification layer | Mode | Blocking |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | behavior | machine/unit | 开发机（rbox）针对产品提交 1fcd54cc284bfad124883385f5236efb88b08d4c 安装线上真包 `mediapilot-0.4.1` 并运行 6 份测试文件全部通过（126 passed, 10 warnings, 15 subtests passed；已有证据：`agents-results/2026-12-28/wheel-041/acceptance/unit/result.md`，提交 `a7d5cf0d9cb905947579fe6d4731fed19cf10fc8`） | 单元与真包兼容性测试 | Automatic | Yes |
| AC-02 | behavior | human | 在装了电脑端 0.4.1 的电脑上打开制作台，连接策划台，能连上，不提示电脑端版本不支持。 | 人工验收 | Human | No |
| AC-03 | behavior | human | 在策划台把一件视频交给制作台，在制作台打开这件视频，制作台收到这件视频，能接着做。 | 人工验收 | Human | No |

## Human acceptance

| ID | Summary | Checklist path | Required role | Blocking |
| --- | --- | --- | --- | --- |
| H-01 | 在装了电脑端 0.4.1 的电脑上打开制作台，连接策划台，能连上，不提示电脑端版本不支持。 | acceptance/human/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 在策划台把一件视频交给制作台，在制作台打开这件视频，制作台收到这件视频，能接着做。 | acceptance/human/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/checklist.md#h-02 | 产品负责人 | No |

## Protected acceptance tests

none

## Requirements-test traceability

| Requirement | Verification | Evidence target | Mode | Blocking |
| --- | --- | --- | --- | --- |
| AC-01 | 开发机安装线上真包 `mediapilot-0.4.1` 运行 6 份测试（引录已有 PASS 记录 `agents-results/2026-12-28/wheel-041/acceptance/unit/result.md`） | agents-results/2026-12-28/accept-desktop-041/acceptance/machine/unit | Automatic | Yes |
| AC-02 | 人工确认电脑端 0.4.1 连接策划台 | acceptance/human/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/checklist.md#h-01 | Human | No |
| AC-03 | 人工确认电脑端 0.4.1 接收并打开视频 | acceptance/human/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/checklist.md#h-02 | Human | No |
| H-01 | 在装了电脑端 0.4.1 的电脑上打开制作台，连接策划台，能连上，不提示电脑端版本不支持。 | acceptance/human/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 在策划台把一件视频交给制作台，在制作台打开这件视频，制作台收到这件视频，能接着做。 | acceptance/human/2026-W53/2026-12-28-Pho_R37-accept-desktop-041/checklist.md#h-02 | 产品负责人 | No |

## Exploratory testing

由产品负责人在装了电脑端 0.4.1 的电脑上打开制作台连接策划台，再交给制作台一件视频并打开，确认都能正常完成。

## Production monitoring and rollback

沿用项目发布和回退流程。

## Risks and open decisions

本次需要在装了电脑端 0.4.1 的电脑上实测，这里拍不到真实界面；机器证据已由开发机验证并提交在 `a7d5cf0d9cb905947579fe6d4731fed19cf10fc8`。
