# Acceptance Contract: 2026-12-31-Pho_R43-speech-cut-fixes

- Task ID: 2026-12-31-Pho_R43-speech-cut-fixes
- Contract version: 1
- Contract status: APPROVED
- Test baseline: PLANNED
- Acceptance owner: 制作台交付组
- Approval evidence: 按需求卡 2026-12-31-Pho_R43-speech-cut-fixes（提交 d16315c6c6c75a4c14cc338e9572d2f812efeffe）定稿，原话见需求卡 raw_request，沿用 H-01 和 H-02。
- Request source: acceptance/requests/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/request.json
- SSOT node: none
- SSOT path: none
- Readiness mode: FORMAL
- Decision refs: none
- Assumption IDs: none
- Invalidation keys: photo.speech-cut-fixes
- AC budget: 4
- Baseline identity: d16315c6c6c75a4c14cc338e9572d2f812efeffe
- Product Context refs: none
- Role Context refs: none
- Resolved Surface Contract refs: none
- Screen Contract ref: none
- Visual Contract refs: none
- UI Change declaration: none
- Human acceptance workspace: acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes

## User and scenario

创作者在制作台精修口播初版，选定同一句要保留的录音，再到 Concat 检查工程。

## Problem

选择第一遍后仍可能播出两遍，重剪失败后选择和画面可能不一致。长清单会漏掉警告，字幕会拆开数字，片段可能错分轨道。

## Expected outcome

那一句只播一遍，是第一遍的声音；「听两遍」里「当前留着」标在第一遍上。
字幕一行不超过 14 个汉字宽，像「8.1」「13×17」这样的数字没有断成两行；片段都在同一条视频轨上。

## Non-goals

切点 30 毫秒音频淡变：等真实导出听到爆音再做。不按停顿自动多剪，剪不剪仍由你在页面上选。剪映线路不动。

## Normal path

在精修页听两遍，选「用第一遍」，重剪完成后回放，再点「去精修」打开工程。

## Exception paths

重剪失败或被停止后回到上一版的选择和画面，说明已退回。重新选择时以当前项目的最新结果为准。

## Invariants

超过八处时可展开全部警告。「一个」不算口水词，「呃」只提示，默认保留。字幕保留完整数字和英文词。

## Data impact

重剪更新初版及精修工程，保留原素材。

## Permissions

沿用项目访问权限，真实 Concat 工程由产品负责人在本人电脑查看。

## Performance and reliability

重剪等待期间保持选择与该次操作一致，超时后核对服务器实际结果。

## Acceptance criteria

| ID | Class | Lane | Requirement | Verification layer | Mode | Blocking |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | behavior | machine/unit | 选第一遍只留一次，失败后选择和画面退回，试听清单可全部展开，口水词只提示。 | 开发机浏览器与粗剪测试 | Automatic | Yes |
| AC-02 | behavior | machine/unit | 字幕按 14 个汉字宽断行，数字和英文词保持完整，连续片段不因亚毫秒误差换轨。 | 开发机字幕与工程测试 | Automatic | Yes |
| AC-03 | behavior | human | 那一句只播一遍，是第一遍的声音；「听两遍」里「当前留着」标在第一遍上。 | 人工验收 | Human | No |
| AC-04 | behavior | human | 字幕一行不超过 14 个汉字宽，像「8.1」「13×17」这样的数字没有断成两行；片段都在同一条视频轨上。 | 人工验收 | Human | No |

## Human acceptance

| ID | Summary | Checklist path | Required role | Blocking |
| --- | --- | --- | --- | --- |
| H-01 | 那一句只播一遍，是第一遍的声音；「听两遍」里「当前留着」标在第一遍上。 | acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 字幕一行不超过 14 个汉字宽，像「8.1」「13×17」这样的数字没有断成两行；片段都在同一条视频轨上。 | acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/checklist.md#h-02 | 产品负责人 | No |

## Protected acceptance tests

none

## Requirements-test traceability

| Requirement | Verification | Evidence target | Mode | Blocking |
| --- | --- | --- | --- | --- |
| AC-01 | test_relay_first_ui.py、test_relay_page_ui.py、test_spoken_batch_roughcut.py | agents-results/2026-12-31/2026-12-31-Pho_R43-speech-cut-fixes/acceptance/machine/unit | Automatic | Yes |
| AC-02 | test_transcript_to_srt.py、test_relay_open.py、test_concat_studio_alignment.py | agents-results/2026-12-31/2026-12-31-Pho_R43-speech-cut-fixes/acceptance/machine/unit | Automatic | Yes |
| AC-03 | 那一句只播一遍，是第一遍的声音；「听两遍」里「当前留着」标在第一遍上。 | acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/checklist.md#h-01 | Human | No |
| AC-04 | 字幕一行不超过 14 个汉字宽，像「8.1」「13×17」这样的数字没有断成两行；片段都在同一条视频轨上。 | acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/checklist.md#h-02 | Human | No |
| H-01 | 那一句只播一遍，是第一遍的声音；「听两遍」里「当前留着」标在第一遍上。 | acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/checklist.md#h-01 | 产品负责人 | No |
| H-02 | 字幕一行不超过 14 个汉字宽，像「8.1」「13×17」这样的数字没有断成两行；片段都在同一条视频轨上。 | acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/checklist.md#h-02 | 产品负责人 | No |

## Exploratory testing

对照两遍录音与精修页的保留标记，核对实际工程中的字幕和视频轨。

## Production monitoring and rollback

按现有流程跟踪重剪失败、重复播放、字幕断行和错轨反馈，异常时保留上一版可用工程。

## Risks and open decisions

入口参考图无法证明 Concat 工程内的字幕与轨道，实际声音也需本人试听。
